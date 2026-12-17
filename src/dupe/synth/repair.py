"""Compile-time rule repair: ask a frontier model to fix replica rules from minimal counterexamples.

The model only ever sees training counterexamples (shrunk sequences with the real app's
observed behaviour). Held-out sequences are never sent. The model is a replaceable
component: anything that maps (source, counterexamples) -> new source fits here.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from typing import Any

MODEL = "claude-opus-5-5"

SYSTEM = """You repair a hand-written Python replica of a real web application's backend.
The replica is used as a training and evaluation environment for AI agents, so its behaviour
must match the real application exactly within its scope.

You receive the replica source and counterexamples: minimal action sequences where the replica
diverges from the real application, with the real application's observed responses and state
changes (IDs shown as <id:N> placeholders, timestamps as <ts>).

Rules for your change:
- Fix the underlying business rule so it generalizes. Never special-case a sequence, a symbol
  name, a specific ID or a step index.
- Keep the public interface unchanged: class MedusaReplica with reset/call/observe/settle, the
  route table, the observed table/column names, and ID generation via _new_id.
- Match the real app's status codes, error types and error messages exactly when they are shown.
- Keep every rule that the counterexamples and the existing comments say is already correct.
- Update comments: mark a rule `CONFIRMED by counterexample` when evidence now supports it, keep
  `GUESS` on rules that are still unobserved.
- Output the complete new file in a single ```python code block, then a short list of the rule
  changes you made, one line each."""


@dataclass
class Counterexample:
    signature: str
    actions: list[dict[str, Any]]
    real_steps: list[dict[str, Any]]  # from the real fixture of the minimal sequence
    replica_steps: list[dict[str, Any]]
    detail: str


def build_prompt(source: str, counterexamples: list[Counterexample], rejected_feedback: str = "") -> str:
    parts = ["## Current replica source\n```python\n" + source + "\n```\n", "## Counterexamples\n"]
    for i, ce in enumerate(counterexamples, 1):
        parts.append(f"### {i}. {ce.signature}\n")
        parts.append("Actions (symbols like {o1} are bound to seed entities; {r1} etc. to created returns):\n```json\n"
                     + json.dumps(ce.actions, indent=1) + "\n```\n")
        parts.append("Real application, per step (status, error, state changes):\n```json\n"
                     + json.dumps(ce.real_steps, indent=1) + "\n```\n")
        parts.append("Replica, per step:\n```json\n" + json.dumps(ce.replica_steps, indent=1) + "\n```\n")
        parts.append(f"First divergence:\n```\n{ce.detail}\n```\n")
    if rejected_feedback:
        parts.append("## Your previous attempt was rejected\n" + rejected_feedback + "\n")
    return "\n".join(parts)


def extract_code(text: str) -> str:
    blocks = re.findall(r"```python\n(.*?)```", text, flags=re.DOTALL)
    if not blocks:
        raise ValueError("model reply contained no ```python block")
    return max(blocks, key=len)


PROVIDERS = ("claude", "gemini")
# gemini-4-carbon: Google's "strongest reasoning model, built for complex software engineering" (paid tier only:
# free-tier quota is 0). gemini-4-hydrogen is on the free tier. Override with DUPE_GEMINI_MODEL.
GEMINI_MODEL = os.environ.get("DUPE_GEMINI_MODEL", "gemini-4-carbon")
CALL_TIMEOUT_S = float(os.environ.get("DUPE_MODEL_TIMEOUT_S", "900"))


def _with_deadline(fn, timeout_s: float = CALL_TIMEOUT_S):
    """Run a model call with a hard deadline. The SDKs honour Retry-After headers (Gemini's free tier sent one of
    ~20 h), which would otherwise block the loop silently. On timeout the worker thread is abandoned (daemon)."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:  # re-raised in the caller
            box["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        raise TimeoutError(f"model call exceeded {timeout_s:.0f}s (rate limit with a long Retry-After, or overload)")
    if "error" in box:
        raise box["error"]
    return box["value"]


def request_repair(source: str, counterexamples: list[Counterexample], rejected_feedback: str = "",
                   provider: str = "claude") -> tuple[str, str, dict]:
    """Returns (new source, model notes, usage info). Credentials come from the environment."""
    prompt = build_prompt(source, counterexamples, rejected_feedback)
    calls = {"gemini": _request_gemini, "claude": _request_claude}
    if provider not in calls:
        raise ValueError(f"unknown provider {provider!r}; expected one of {PROVIDERS}")
    return _retry_transient(lambda: _with_deadline(lambda: calls[provider](prompt)))


TRANSIENT_MARKERS = ("503", "service_unavailable", "high demand", "overloaded", "529", "502", "504")
BACKOFF_S = (30, 60, 120, 240, 480)  # 6 attempts over ~15.5 minutes of waiting


def _retry_transient(fn, backoff: tuple[float, ...] = BACKOFF_S, sleep=None, log=print):
    """Retry only temporary overload errors. Quota errors (e.g. 'limit: 0 ... Free Tier') fail immediately."""
    import time

    sleep = sleep or time.sleep
    for attempt in range(len(backoff) + 1):
        try:
            return fn()
        except Exception as e:
            text = repr(e).lower()
            if attempt == len(backoff) or not any(m in text for m in TRANSIENT_MARKERS):
                raise
            log(f"  model temporarily unavailable ({text[:90]}...); retry {attempt + 1}/{len(backoff)} in {backoff[attempt]}s")
            sleep(backoff[attempt])


def _split_reply(text: str) -> tuple[str, str]:
    code = extract_code(text)
    return code, text[text.rfind("```") + 3:].strip()


def _request_gemini(prompt: str) -> tuple[str, str, dict]:
    """Gemini via the google-genai Interactions API (docs read 2026-12-16). Reads GEMINI_API_KEY."""
    from google import genai

    client = genai.Client()
    interaction = client.interactions.create(
        model=GEMINI_MODEL,
        system_instruction=SYSTEM,
        input=prompt,
        # Non-streaming gemini-4-carbon caps output at 32,768 tokens, thinking included.
        generation_config={"thinking_level": "high", "max_output_tokens": 32768},
    )
    if not interaction.output_text:
        raise RuntimeError(f"Gemini returned no text (status={interaction.status!r}, errors={interaction.errors!r})")
    code, notes = _split_reply(interaction.output_text)
    u = interaction.usage
    usage = {"model": GEMINI_MODEL, "status": str(interaction.status), "input_tokens": u.total_input_tokens or 0,
             "output_tokens": u.total_output_tokens or 0, "thought_tokens": u.total_thought_tokens or 0}
    return code, notes, usage


def _request_claude(prompt: str) -> tuple[str, str, dict]:
    import anthropic

    client = anthropic.Anthropic()
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=64000,
        thinking={"type": "adaptive"},
        output_config={"effort": "high"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # if the request is declined, the API retries it on a fallback model
        system=SYSTEM,
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        message = stream.get_final_message()
    if message.stop_reason == "refusal":
        raise RuntimeError(f"model declined the request: {message.stop_details}")
    if message.stop_reason == "max_tokens":
        raise RuntimeError("model reply was cut off at max_tokens")
    code, notes = _split_reply("".join(b.text for b in message.content if b.type == "text"))
    usage = {"model": message.model, "input_tokens": message.usage.input_tokens,
             "output_tokens": message.usage.output_tokens}
    return code, notes, usage
