from dupe.conform.compare import first_divergence
from dupe.conform.shrink import shrink
from dupe.contracts import Action


def step(label, status=200, error_type=None, msg=None, changes=()):
    return {"label": label, "status": status, "error_type": error_type, "error_message": msg, "changes": list(changes)}


def fx(*steps):
    return {"seed_id": "s1", "steps": list(steps)}


REFUND = {"table": "refund", "kind": "added", "key": ["<id:9>"], "fields": {"amount": [None, 40]}}
PC = {"table": "payment_collection", "kind": "changed", "key": ["<id:2>"], "fields": {"refunded_amount": [0, 40]}}


def test_identical_behaviour_has_no_divergence():
    a = fx(step("capture"), step("refund", 400, "invalid_data", "too much"))
    assert first_divergence(a, a) is None


def test_status_divergence_is_reported_at_first_step_only():
    real = fx(step("capture"), step("confirm_receive", 200), step("x", 500))
    rep = fx(step("capture"), step("confirm_receive", 400, "not_allowed"), step("x", 200))
    d = first_divergence(real, rep)
    assert d.step == 1 and d.kind == "status"
    assert d.signature == "confirm_receive|status|real=200:None|replica=400:not_allowed"


def test_state_divergence_signature_names_tables_and_fields():
    real = fx(step("cancel", changes=[REFUND, PC]))
    rep = fx(step("cancel", changes=[{**PC, "fields": {"status": ["authorized", "canceled"]}}]))
    d = first_divergence(real, rep)
    assert d.kind == "state"
    assert d.signature == "cancel|state|payment_collection.refunded_amount,payment_collection.status,refund:added-missing-in-replica"


def test_shrink_keeps_only_needed_actions():
    acts = [Action(method="POST", path=f"/{n}", label=n) for n in ["a", "capture", "b", "cancel", "c", "d"]]

    def oracle(seq):  # divergence needs capture followed by cancel
        labels = [a.label for a in seq]
        return "SIG" if "capture" in labels and "cancel" in labels[labels.index("capture"):] else None

    out = shrink(acts, oracle, "SIG", divergence_step=3)
    assert [a.label for a in out] == ["capture", "cancel"]


def test_gate_rejects_crashing_candidate_even_if_score_improves():
    from dupe.conform.compare import Divergence
    from dupe.conform.evaluate import Evaluation
    from dupe.synth.loop import gate

    base = Evaluation(sequences=10, agreeing=2, steps_total=80, steps_before_divergence=20)
    crash = Divergence(0, "replica_crash", "crash", "TypeError('int * None')", "replica_crash|TypeError")
    cand = Evaluation(sequences=10, agreeing=6, steps_total=80, steps_before_divergence=60, crashes=1,
                      signatures={"replica_crash|TypeError": [("random-0-1", crash)]})
    assert "never crash" in gate(cand, base)
    cand_ok = Evaluation(sequences=10, agreeing=6, steps_total=80, steps_before_divergence=60)
    assert gate(cand_ok, base) == ""
    assert "no improvement" in gate(base, base)
