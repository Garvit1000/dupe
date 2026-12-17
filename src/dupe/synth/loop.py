"""The conformance-driven repair loop (blueprint section 8).

    evaluate on TRAIN -> shrink top-K divergences against the real app -> model repairs rules
    -> accept only if goldens still agree and TRAIN agreement strictly improves -> repeat
    finally: score the initial and final replica on HOLDOUT (never shown to the model)

Generated code runs in this process. Mitigation: the API key is removed from os.environ
before any candidate is loaded, so candidates cannot read it. Candidates can still reach
the network; full isolation (separate no-network container) is a later step.
"""

from __future__ import annotations

import inspect
import json
import os
import time
from pathlib import Path
from typing import Any

from dupe.adapters.medusa import SCOPE, MedusaDriver
from dupe.conform.compare import first_divergence
from dupe.conform.evaluate import Case, Evaluation, evaluate, load_replica_class, markdown_report
from dupe.conform.shrink import shrink
from dupe.synth.repair import Counterexample, build_prompt, request_repair
from dupe.traces.fixture import fixture_from_trace
from dupe.traces.record import run_sequence

PRICE_PER_MTOK = {"input": 4.00, "output": 20.00}  # claude-opus-5-5


def _score(ev: Evaluation) -> tuple[int, int]:
    return (ev.agreeing, ev.steps_before_divergence)


def _golden_ok(ev: Evaluation) -> bool:
    return not any(seq.startswith("golden/") for hits in ev.signatures.values() for seq, _ in hits)


def gate(cand_ev: Evaluation, base_ev: Evaluation) -> str:
    """Acceptance gate. Returns "" to accept, otherwise the rejection reason (sent back to the model).
    Order matters: a crashing replica is never acceptable, even if its agreement score improved."""
    if cand_ev.crashes:
        sig, hits = next((s, h) for s, h in cand_ev.signatures.items() if s.startswith("replica_crash"))
        return (f"the replica raised an exception in {cand_ev.crashes} sequences, e.g. {hits[0][1].detail} "
                f"(first seen in {hits[0][0]}); a replica must never crash")
    if not _golden_ok(cand_ev):
        return "a golden sequence now diverges: " + ", ".join(
            sig for sig, hits in cand_ev.signatures.items() if any(s.startswith("golden/") for s, _ in hits))
    if _score(cand_ev) <= _score(base_ev):
        return f"no improvement on train: {cand_ev.summary()} vs {base_ev.summary()}"
    return ""


def _pair(real: MedusaDriver, replica_cls, actions) -> tuple[Any, dict, dict]:
    kw = dict(app="medusa", app_version="2.24.1", seed_id="s1", sequence_id="pair", actions=actions)
    real_fx = fixture_from_trace(run_sequence(real, system="real", settle_s=1.0, **kw), SCOPE)
    rep_fx = fixture_from_trace(run_sequence(replica_cls(), system="replica", **kw), SCOPE)
    return first_divergence(real_fx, rep_fx), real_fx, rep_fx


def _slim(steps: list[dict]) -> list[dict]:
    return [{k: s[k] for k in ("label", "status", "error_type", "error_message", "changes")} for s in steps]


def collect_counterexamples(real: MedusaDriver, replica_cls, ev: Evaluation, cases: dict[str, Case],
                            k: int, log) -> list[Counterexample]:
    out: list[Counterexample] = []
    for sig, hits in sorted(ev.signatures.items(), key=lambda kv: -len(kv[1]))[:k]:
        seq_id, div = hits[0]
        if sig.startswith("replica_crash"):
            out.append(Counterexample(sig, [a.model_dump(include={"method", "path", "body"}) for a in cases[seq_id][2]],
                                      [], [], div.detail))
            continue
        target = sig

        def oracle(acts):
            d, _, _ = _pair(real, replica_cls, acts)
            return d.signature if d else None

        t0 = time.perf_counter()
        minimal = shrink(cases[seq_id][2], oracle, target, div.step)
        d, real_fx, rep_fx = _pair(real, replica_cls, minimal)
        if d is None or d.signature != target:
            log(f"  skip {sig}: did not reproduce on re-run (possibly nondeterministic)")
            continue
        log(f"  shrunk {sig}: {len(cases[seq_id][2])} -> {len(minimal)} actions ({time.perf_counter() - t0:.0f}s)")
        out.append(Counterexample(sig, [a.model_dump(include={"method", "path", "body"}) for a in minimal],
                                  _slim(real_fx["steps"]), _slim(rep_fx["steps"]), d.detail))
    return out


def prepare_round(base: Path | None, train: list[Case], out_dir: Path, k: int, log=print) -> Evaluation:
    """External-repairer mode, step 1: score `base` on train, shrink top-K divergences, write prompt.md.

    Any coding agent (or person) then writes out_dir/medusa_replica.py; `check_candidate` judges it.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    base_cls = load_replica_class(base)
    base_path = base or Path(inspect.getfile(base_cls))
    ev = evaluate(base_cls, train)
    log(f"base {base_path}: train {ev.summary()}")
    ces = collect_counterexamples(MedusaDriver(), base_cls, ev, {c[0]: c for c in train}, k, log)
    from dupe.synth.repair import SYSTEM
    (out_dir / "prompt.md").write_text("# Instructions\n" + SYSTEM + "\n\n" + build_prompt(base_path.read_text(), ces)
                                       + f"\n\n# Write the repaired file to {out_dir / 'medusa_replica.py'}\n")
    (out_dir / "base.txt").write_text(str(base_path))
    log(f"prompt: {out_dir / 'prompt.md'} ({len(ces)} counterexamples)")
    return ev


def check_candidate(base: Path | None, candidate: Path, train: list[Case], log=print) -> tuple[bool, str]:
    """External-repairer mode, step 2: accept only if goldens agree and train agreement strictly improves."""
    base_ev = evaluate(load_replica_class(base), train)
    try:
        cand_ev = evaluate(load_replica_class(candidate), train)
    except Exception as e:
        return False, f"candidate failed to load: {e!r}"
    log(f"base:      {base_ev.summary()}\ncandidate: {cand_ev.summary()}")
    for sig, hits in sorted(cand_ev.signatures.items(), key=lambda kv: -len(kv[1])):
        log(f"  {len(hits):3d}x  {sig}")
    reason = gate(cand_ev, base_ev)
    return (False, reason) if reason else (True, "accepted")


KEY_VARS = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")


def run_repair(train: list[Case], holdout: list[Case], out_dir: Path, iters: int, k: int, dry_run: bool,
               provider: str = "claude", log=print) -> dict:
    keys = {v: os.environ.pop(v) for v in KEY_VARS if v in os.environ}  # hide from generated code (see docstring)
    out_dir.mkdir(parents=True, exist_ok=True)
    real = MedusaDriver()
    train_by_id = {c[0]: c for c in train}

    current_cls = load_replica_class(None)
    current_path = Path(inspect.getfile(current_cls))
    current_ev = evaluate(current_cls, train)
    history = [{"iteration": 0, "replica": str(current_path), "train": current_ev.summary(), "accepted": True}]
    log(f"iter 0 (hand-written): train {current_ev.summary()}")
    usage_total = {"input_tokens": 0, "output_tokens": 0}
    feedback = ""

    for it in range(1, iters + 1):
        if not current_ev.signatures:
            log("no divergences left on train; stopping")
            break
        it_dir = out_dir / f"iter_{it}"
        it_dir.mkdir(exist_ok=True)
        ces = collect_counterexamples(real, current_cls, current_ev, train_by_id, k, log)
        if not ces:
            log("no reproducible counterexamples; stopping")
            break
        source = current_path.read_text()
        (it_dir / "prompt.md").write_text(build_prompt(source, ces, feedback))
        if dry_run:
            log(f"dry run: prompt written to {it_dir / 'prompt.md'} ({len(ces)} counterexamples); no model call")
            break
        os.environ.update(keys)  # credentials exist only while the model is being called
        try:
            code, notes, usage = request_repair(source, ces, feedback, provider=provider)
        except Exception as e:
            history.append({"iteration": it, "accepted": False, "reason": f"model call failed: {e!r}"})
            log(f"iter {it}: model call failed: {e!r}")
            break
        finally:
            for v in KEY_VARS:
                os.environ.pop(v, None)
        for t in ("input_tokens", "output_tokens"):
            usage_total[t] += usage[t]
        cand_path = it_dir / "medusa_replica.py"
        cand_path.write_text(code)
        (it_dir / "notes.md").write_text(notes + f"\n\nusage: {usage}\n")
        try:
            cand_cls = load_replica_class(cand_path)
            cand_ev = evaluate(cand_cls, train)
        except Exception as e:
            cand_ev, cand_cls = None, None
            reason = f"candidate failed to load: {e!r}"
        else:
            reason = gate(cand_ev, current_ev)
        accepted = not reason
        history.append({"iteration": it, "replica": str(cand_path), "accepted": accepted, "reason": reason,
                        "counterexamples": [c.signature for c in ces], "usage": usage,
                        "train": cand_ev.summary() if cand_ev else None})
        log(f"iter {it}: {'ACCEPTED' if accepted else 'rejected'} {cand_ev.summary() if cand_ev else ''} {reason}")
        if accepted:
            current_path, current_cls, current_ev, feedback = cand_path, cand_cls, cand_ev, ""
        else:
            feedback = reason

    result: dict[str, Any] = {"history": history, "final_replica": str(current_path), "usage": usage_total,
                              "provider": provider,
                              # Claude prices are known here; for Gemini, check Google's pricing page.
                              "cost_usd": round(usage_total["input_tokens"] / 1e6 * PRICE_PER_MTOK["input"]
                                                + usage_total["output_tokens"] / 1e6 * PRICE_PER_MTOK["output"], 3)
                              if provider == "claude" else None}
    if holdout and not dry_run:
        before = evaluate(load_replica_class(None), holdout)
        after = evaluate(current_cls, holdout)
        result["holdout"] = {"before": before.summary(), "after": after.summary()}
        (out_dir / "holdout_before.md").write_text(markdown_report("Holdout: hand-written replica", before))
        (out_dir / "holdout_after.md").write_text(markdown_report("Holdout: repaired replica", after))
        log(f"HOLDOUT before: {before.summary()}\nHOLDOUT after:  {after.summary()}")
    (out_dir / "summary.json").write_text(json.dumps(result, indent=2))
    return result
