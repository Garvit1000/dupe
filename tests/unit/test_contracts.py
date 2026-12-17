from dupe.contracts import Action, Observation, Response, Step, Trace


def test_trace_round_trips_through_json():
    step = Step(
        index=0,
        action=Action(method="POST", path="/admin/orders/{o1}/cancel"),
        response=Response(status=200, body={"ok": True}),
        before=Observation(entities={"order": [{"id": "{o1}", "status": "pending"}]}),
        after=Observation(entities={"order": [{"id": "{o1}", "status": "canceled"}]}),
        elapsed_ms=12.5,
    )
    trace = Trace(system="real", app="medusa", app_version="pinned", seed_id="s0", sequence_id="q0", steps=[step])
    assert Trace.model_validate_json(trace.model_dump_json()) == trace
