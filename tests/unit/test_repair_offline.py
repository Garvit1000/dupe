import pytest

from dupe.synth.repair import Counterexample, _split_reply, build_prompt, request_repair


def test_split_reply_takes_largest_python_block_and_notes():
    text = "intro\n```python\nx = 1\n```\n```python\nclass MedusaReplica:\n    pass\n```\n- fixed refund rule"
    code, notes = _split_reply(text)
    assert code.startswith("class MedusaReplica") and notes == "- fixed refund rule"


def test_reply_without_code_is_an_error():
    with pytest.raises(ValueError):
        _split_reply("I could not do it")


def test_unknown_provider_is_rejected():
    with pytest.raises(ValueError):
        request_repair("src", [], provider="openai")


def test_prompt_contains_source_counterexample_and_feedback():
    ce = Counterexample("cancel|state|refund", [{"method": "POST", "path": "/x"}], [{"status": 200}], [{"status": 400}], "detail")
    p = build_prompt("SOURCE", [ce], rejected_feedback="golden broke")
    assert "SOURCE" in p and "cancel|state|refund" in p and "golden broke" in p and "detail" in p


def test_deadline_stops_a_hanging_call():
    import time
    from dupe.synth.repair import _with_deadline
    t0 = time.time()
    with pytest.raises(TimeoutError):
        _with_deadline(lambda: time.sleep(30), timeout_s=0.5)
    assert time.time() - t0 < 5
    assert _with_deadline(lambda: 42, timeout_s=5) == 42


def test_transient_errors_are_retried_but_quota_errors_are_not():
    from dupe.synth.repair import _retry_transient
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("Error code: 503 - high demand")
        return "ok"

    assert _retry_transient(flaky, backoff=(0, 0, 0), sleep=lambda s: None, log=lambda m: None) == "ok"
    assert calls["n"] == 3

    def no_quota():
        raise RuntimeError("Error code: 429 - limit: 0 input tokens per minute on Free Tier")

    with pytest.raises(RuntimeError):
        _retry_transient(no_quota, backoff=(0, 0), sleep=lambda s: None, log=lambda m: None)
