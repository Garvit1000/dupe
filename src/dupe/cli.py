"""Dupe command-line interface."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import statistics
import time
from collections import Counter
from pathlib import Path

import typer

from dupe import __version__

app = typer.Typer(help="Compile real software into conformance-verified environments.", no_args_is_help=True)

GOLDEN_DIR = Path("tests/golden/medusa")
TRACE_DIR = Path("experiments/traces")


@app.callback()
def main() -> None:
    """Compile real software into conformance-verified environments."""


@app.command()
def version() -> None:
    """Print the Dupe version."""
    typer.echo(__version__)


@app.command("app-check")
def app_check(name: str, seed_id: str = typer.Option("", help="Also reset to this seed and read its state.")) -> None:
    """Check an app file, and that the running app matches it: login, readiness, every watched table and column."""
    from dupe.adapters.http_app import HttpAppDriver
    from dupe.app import load_app

    spec = load_app(name)
    typer.echo(f"{spec.name} {spec.version}: {len(spec.tables)} tables, {len(spec.operations)} operations, IDs: {spec.ids.style}")
    d = HttpAppDriver(spec)
    if seed_id:
        d.reset(seed_id)
    else:
        d.wait_ready()
    for actor in spec.auth:
        d._headers(actor)
        typer.echo(f"  login as {actor}: ok")
    for table, rows in d.observe().entities.items():
        typer.echo(f"  table {table}: {len(rows)} rows")
    typer.echo("app file matches the running app")


@app.command("build-init")
def build_init(name: str, run: Path = typer.Option(..., help="Folder for this build."), store: list[str] = typer.Option(["s1"]),
               train: list[Path] = typer.Option(..., help="Recordings the writer learns from."),
               check: list[Path] = typer.Option(..., help="Recordings kept hidden; they decide what is accepted.")) -> None:
    """Prepare a build: the writer's workspace, and the hidden tests beside it."""
    from dupe.build.workspace import create

    up = "/".join([".."] * (len(run.parts) + 1))
    extra = f"-e DUPE_APPS_DIR={os.environ['DUPE_APPS_DIR']} " if os.environ.get("DUPE_APPS_DIR") else ""
    create(run, name, store, train, check, f'cd "$(dirname "$0")/{up}" && docker compose -f docker-compose.dev.yml run --rm -T {extra}sealed '
                                           f"python -m dupe.cli build-check {run.as_posix()} 2>&1 | grep -v '^ Container'")
    typer.echo(f"ready: {run / 'workspace'}")


@app.command("build-add")
def build_add(run: Path, train: list[Path] = typer.Option(..., help="New recordings to learn from.")) -> None:
    """Give the writer more recordings. Their tests show where the accepted dupe is still wrong."""
    from dupe.build.run import Build
    from dupe.build.workspace import create

    b, w = Build(run), run / "workspace"
    script = (w / "check.sh").read_text().splitlines()[-1]
    create(run, b.config["app"], b.config["stores"], [Path(p) for p in b.config["train"]] + list(train),
           [Path(p) for p in b.config["check"]], script)
    typer.echo(Build(run).check(3))


@app.command("build-check")
def build_check(run: Path, limit: int = 8) -> None:
    """Test the current dupe.py against the known recordings and show the most important mistakes."""
    from dupe.build.run import Build

    typer.echo(Build(run).check(limit))


@app.command("build-submit")
def build_submit(run: Path) -> None:
    """Decide whether the current dupe.py becomes the next accepted version (known and hidden tests)."""
    from dupe.build.run import Build

    typer.echo(json.dumps(Build(run).submit(), indent=1))


@app.command("exam")
def exam(name: str, dupe: Path = typer.Option(None, help="Another dupe to examine; default: the AI-built one of this app.")) -> None:
    """Score a dupe on recordings of a store its writer never saw. Needs no real app."""
    from dupe.build.feedback import render
    from dupe.build.judge import judge, load_tests
    from dupe.conform.bodies import score_files
    from dupe.conform.evaluate import load_replica_class

    folder = Path(os.environ.get("DUPE_APPS_DIR", "apps")) / name
    recordings = folder / "exam.jsonl.gz"
    cls = load_replica_class(dupe or folder / "dupe.py")
    v, b = judge(cls, load_tests([recordings])), score_files(cls(), [recordings])
    typer.echo(f"full answers equal to the real app: {sum(b.matching.values())} of {sum(b.responses.values())}"
               + (f" ({b.diverged} sequences stopped early)" if b.diverged else ""))
    typer.echo(f"strict tests passed (status, error, database rows and answer): {len(v.passed)} of {v.total}"
               + (f" ({v.bad_cuts} more set aside: right in the full recording, wrong only in the shortened test)" if v.bad_cuts else ""))
    if v.mistakes:
        typer.echo(render(v, 5))


@app.command("app-base")
def app_base(name: str, force: bool = typer.Option(False, help="Replace an existing base.")) -> None:
    """Save the freshly installed app as the base of all its seeds."""
    from dupe.adapters.http_app import HttpAppDriver
    from dupe.adapters.seeding import save_base
    from dupe.app import load_app

    typer.echo(f"saved {save_base(HttpAppDriver(load_app(name)), force)}")


@app.command("seed-build")
def seed_build(name: str, seed_id: str) -> None:
    """Build a seed from its plan file through the app's API, with its state and facts."""
    from dupe.adapters.http_app import HttpAppDriver, save_seed_facts, save_seed_state
    from dupe.adapters.seeding import build_seed
    from dupe.app import load_app

    d = HttpAppDriver(load_app(name))
    seed = build_seed(d, seed_id)
    typer.echo(f"{seed['description']}\n{seed['bindings']}\nsaved {save_seed_state(d, seed_id)}\nsaved {save_seed_facts(d, seed_id)}")


@app.command("seed-facts")
def seed_facts(name: str, seed_id: str = "s1") -> None:
    """Save what a dupe may know about a seed besides its state: first answers, full rows and named facts."""
    from dupe.adapters.http_app import HttpAppDriver, save_seed_facts
    from dupe.app import load_app

    typer.echo(f"saved {save_seed_facts(HttpAppDriver(load_app(name)), seed_id)}")


@app.command()
def record(name: str, seed_id: str = "s1", budget: int = typer.Option(500, help="Requests to spend on the real app."),
           out: Path = typer.Option(..., help="JSONL file for the recordings; must not exist yet."),
           rng: int = typer.Option(0, help="Seed of the recorder's own choices.")) -> None:
    """Record how the real app behaves, spending requests where most can be learned (see dupe.explore.smart)."""
    from dupe.adapters.http_app import HttpAppDriver, load_seed_file
    from dupe.app import load_app
    from dupe.explore.smart import Recorder
    from dupe.traces.record import append_jsonl

    if out.exists():
        raise typer.BadParameter(f"{out} exists already")
    spec = load_app(name)
    rec = Recorder(spec, load_seed_file(spec, seed_id), seed_id, lambda: HttpAppDriver(spec), rng_seed=rng, settle_s=1.0)
    st = rec.run(budget, lambda t: append_jsonl(out, t), log=typer.echo)
    typer.echo(f"{st.requests} requests in {st.sequences} sequences ({st.seconds:.0f}s): {st.situations} situations, "
               f"{st.outcomes} different outcomes -> {out}")


@app.command("medusa-base")
def medusa_base(force: bool = typer.Option(False, help="Overwrite an existing base snapshot.")) -> None:
    """Snapshot the current (freshly booted) Medusa database as the base for all seeds."""
    from dupe.adapters.medusa import BASE_TEMPLATE, MedusaDriver

    d = MedusaDriver()
    if d.db.has_snapshot(BASE_TEMPLATE) and not force:
        raise typer.BadParameter(f"{BASE_TEMPLATE} exists; pass --force to overwrite")
    orders = d.db.query('SELECT count(*) AS n FROM "order"')[0]["n"]
    if orders:
        typer.echo(f"warning: database already has {orders} orders; base should be a fresh boot", err=True)
    d.db.snapshot(BASE_TEMPLATE)
    d.wait_ready()
    typer.echo(f"saved {BASE_TEMPLATE}")


@app.command("medusa-seed")
def medusa_seed(seed_id: str = "s1") -> None:
    """Build a seed state (orders via real checkout) and save it as a template + bindings file."""
    from dupe.adapters.medusa import MedusaDriver, build_seed

    seed = build_seed(MedusaDriver(), seed_id)
    typer.echo(json.dumps(seed, indent=2))


def _state_hash(d) -> str:
    from dupe.traces.canonical import canonicalize

    blob = json.dumps(canonicalize(d.observe().entities), sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


@app.command("reset-check")
def reset_check(seed_id: str = "s1", n: int = 10) -> None:
    """Reset N times; every reset must give the same canonical state. Reports reset latency."""
    from dupe.adapters.medusa import MedusaDriver, mutate_once

    d = MedusaDriver()
    hashes, times = [], []
    for i in range(n):
        if i % 2 == 1:
            mutate_once(d)  # dirty the state between resets so a no-op reset cannot pass
        t0 = time.perf_counter()
        d.reset(seed_id)
        times.append(time.perf_counter() - t0)
        hashes.append(_state_hash(d))
    counts = Counter(hashes)
    typer.echo(f"resets: {n}  distinct canonical states: {len(counts)}  {dict(counts)}")
    typer.echo(f"reset seconds: p50={statistics.median(times):.2f} max={max(times):.2f}")
    if len(counts) != 1:
        raise typer.Exit(1)


@app.command()
def golden(action: str = typer.Argument(..., help="record | check"), name: str = typer.Option("", help="One sequence only.")) -> None:
    """Record golden fixtures from the real app, or check that the app still reproduces them."""
    from dupe.adapters.medusa import SCOPE, MedusaDriver
    from dupe.adapters.medusa_golden import GOLDEN, UNRELATED_SYMBOLS
    from dupe.conform.diff import diff, touching
    from dupe.traces.fixture import compare_fixtures, fixture_from_trace
    from dupe.traces.record import append_jsonl, run_sequence

    d = MedusaDriver()
    failed = False
    for seq_name, actions in GOLDEN.items():
        if name and seq_name != name:
            continue
        trace = run_sequence(d, system="real", app="medusa", app_version="2.24.1", seed_id="s1",
                             sequence_id=seq_name, actions=actions)
        fx = fixture_from_trace(trace, SCOPE)
        unrelated = {d.bindings[s] for s in UNRELATED_SYMBOLS}
        leaks = [c for s in trace.steps for c in touching(diff(s.before.entities, s.after.entities, SCOPE), unrelated)]
        summary = " ".join(f"{st['label']}={st['status']}" for st in fx["steps"])
        typer.echo(f"{seq_name}: {summary}")
        if leaks:
            failed = True
            typer.echo(f"  UNRELATED STATE CHANGED: {leaks}")
        path = GOLDEN_DIR / f"{seq_name}.json"
        if action == "record":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(fx, indent=2) + "\n")
            append_jsonl(TRACE_DIR / "golden_raw.jsonl", trace)
        elif action == "check":
            problems = compare_fixtures(json.loads(path.read_text()), fx)
            if problems:
                failed = True
                typer.echo("  MISMATCH:\n  " + "\n  ".join(problems))
        else:
            raise typer.BadParameter("action must be record or check")
    if failed:
        raise typer.Exit(1)


@app.command("explore-random")
def explore_random(n: int = 10, length: int = 8, seed: int = 0) -> None:
    """Run N random-walk sequences on the real app and save raw traces (baseline explorer)."""
    from dupe.adapters.medusa import MedusaDriver
    from dupe.explore.random_walk import generate
    from dupe.traces.record import append_jsonl, run_sequence

    d = MedusaDriver()
    out = TRACE_DIR / f"random_seed{seed}.jsonl"
    outcomes: Counter[str] = Counter()
    t0 = time.perf_counter()
    for i in range(n):
        actions = generate(seed * 100_000 + i, length)
        trace = run_sequence(d, system="real", app="medusa", app_version="2.24.1", seed_id="s1",
                             sequence_id=f"random-{seed}-{i}", actions=actions, settle_s=1.0)
        append_jsonl(out, trace)
        for s in trace.steps:
            outcomes[f"{s.action.label}:{s.response.status}"] += 1
    dt = time.perf_counter() - t0
    typer.echo(f"{n} sequences x {length} steps in {dt:.1f}s ({n * length / dt:.2f} steps/s incl. resets) -> {out}")
    for k, v in sorted(outcomes.items()):
        typer.echo(f"  {k}: {v}")


@app.command("medusa-seed-state")
def medusa_seed_state(seed_id: str = "s1") -> None:
    """Save the real app's observed state at a seed as the replica's starting state."""
    from dupe.adapters.medusa import MedusaDriver
    from dupe.replica.medusa_replica import seed_state_path

    d = MedusaDriver()
    d.reset(seed_id)
    path = seed_state_path(seed_id)
    path.write_text(json.dumps(d.observe().entities, indent=1) + "\n")
    typer.echo(f"saved {path}")


@functools.cache
def _real_driver():
    from dupe.adapters.medusa import MedusaDriver

    return MedusaDriver()


def _pair_signature(actions, seed_id: str = "s1", replica: Path | None = None):
    """Run actions on the real app and on the replica; return (divergence, real_fx, replica_fx)."""
    from dupe.adapters.medusa import SCOPE
    from dupe.conform.compare import first_divergence
    from dupe.conform.evaluate import load_replica_class
    from dupe.traces.fixture import fixture_from_trace
    from dupe.traces.record import run_sequence

    kw = dict(app="medusa", app_version="2.24.1", seed_id=seed_id, sequence_id="pair", actions=actions)
    real = fixture_from_trace(run_sequence(_real_driver(), system="real", settle_s=1.0, **kw), SCOPE)
    rep = fixture_from_trace(run_sequence(load_replica_class(replica)(), system="replica", **kw), SCOPE)
    return first_divergence(real, rep), real, rep


@app.command()
def conform(traces: list[Path] = typer.Option([], help="Recorded real traces (JSONL) to replay on the replica."),
            golden_fixtures: bool = typer.Option(True, help="Also compare against tests/golden/medusa fixtures."),
            replica: Path = typer.Option(None, help="Candidate replica file (default: hand-written replica)."),
            report: Path = typer.Option(Path("experiments/reports/conform-latest.md"))) -> None:
    """Replay recorded real behaviour on the replica and report distinct first divergences."""
    from dupe.conform.evaluate import evaluate, load_cases, load_replica_class, markdown_report

    ev = evaluate(load_replica_class(replica), load_cases(traces, golden_fixtures))
    text = markdown_report(f"Conformance report: {replica or 'hand-written replica'} vs real Medusa 2.24.1", ev)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text)
    typer.echo("\n".join(text.splitlines()[:5]))
    for sig, hits in sorted(ev.signatures.items(), key=lambda kv: -len(kv[1])):
        typer.echo(f"  {len(hits):3d}x  {sig}")
    typer.echo(f"report: {report}")


@app.command()
def repair(train: list[Path] = typer.Option(..., help="Real traces the model may learn from (counterexamples)."),
           holdout: list[Path] = typer.Option([], help="Real traces never shown to the model; scored at the end."),
           iters: int = 4, k: int = typer.Option(3, help="Counterexamples (distinct signatures) per iteration."),
           out: Path = typer.Option(Path("experiments/repair/run")),
           dry_run: bool = typer.Option(False, help="Build counterexamples and the prompt, but call no model."),
           provider: str = typer.Option("claude", help="Repair model provider: claude (ANTHROPIC_API_KEY) or gemini (GEMINI_API_KEY).")) -> None:
    """Conformance-driven repair loop: shrink divergences, let the model fix the rules, accept only improvements."""
    from dupe.conform.evaluate import load_cases
    from dupe.synth.loop import run_repair

    result = run_repair(load_cases(train, True), load_cases(holdout, False), out, iters, k, dry_run,
                        provider=provider, log=typer.echo)
    cost = f"${result['cost_usd']}" if result["cost_usd"] is not None else "see the provider's pricing page"
    typer.echo(f"model usage: {result['usage']}  approx cost: {cost}  -> {out / 'summary.json'}")


@app.command("repair-prepare")
def repair_prepare(train: list[Path] = typer.Option(...), out: Path = typer.Option(...),
                   base: Path = typer.Option(None, help="Replica to repair (default: hand-written)."),
                   k: int = 3) -> None:
    """External-repairer mode: write a repair prompt from shrunk training counterexamples."""
    from dupe.conform.evaluate import load_cases
    from dupe.synth.loop import prepare_round

    prepare_round(base, load_cases(train, True), out, k, log=typer.echo)


@app.command("repair-check")
def repair_check(candidate: Path, train: list[Path] = typer.Option(...),
                 base: Path = typer.Option(None, help="Replica the candidate must beat (default: hand-written).")) -> None:
    """External-repairer mode: accept a candidate only if goldens agree and train agreement improves."""
    from dupe.conform.evaluate import load_cases
    from dupe.synth.loop import check_candidate

    ok, reason = check_candidate(base, candidate, load_cases(train, True), log=typer.echo)
    typer.echo(("ACCEPTED" if ok else "REJECTED") + f": {reason}")
    if not ok:
        raise typer.Exit(1)


@app.command("mutation-bench")
def mutation_bench(budget: int = 200, length: int = 8, seeds: int = 5,
                   policies: list[str] = typer.Option(["random", "coverage"]),
                   report: Path = typer.Option(Path("experiments/reports/mutation-bench.md"))) -> None:
    """Exploration benchmark: how quickly each explorer exposes planted bugs (offline, replica vs mutants)."""
    from dupe.conform.mutants import MUTANTS
    from dupe.conform.mutation_bench import run_seed, summarize

    t0 = time.perf_counter()
    results = [run_seed(p, s, budget, length, MUTANTS) for p in policies for s in range(seeds)]
    text = summarize(results, MUTANTS, budget)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text)
    typer.echo(text + f"\n({time.perf_counter() - t0:.0f}s) report: {report}")


@app.command("explore-compare")
def explore_compare(budget: int = 160, length: int = 8, seeds: int = 2,
                    policies: list[str] = typer.Option(["random", "coverage"]),
                    replica: Path = typer.Option(Path("src/dupe/replica/medusa_replica_repaired.py")),
                    out: Path = typer.Option(Path("experiments/traces/explore_compare")),
                    report: Path = typer.Option(Path("experiments/reports/explore-compare-real.md"))) -> None:
    """Explorers on the REAL app: distinct replica-vs-real divergences found per real-app step."""
    from dupe.conform.real_explore import run_compare, summarize

    runs = run_compare(policies, list(range(seeds)), budget, length, replica, out, log=typer.echo)
    text = summarize(runs, replica.name, budget)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text)
    typer.echo(text + f"report: {report}")


@app.command("tasks-verify")
def tasks_verify(backends: list[str] = typer.Option(["real", "dupe", "handwritten"]),
                 report: Path = typer.Option(Path("experiments/reports/tasks-verify.md"))) -> None:
    """Run every task's reference solution (expect reward 1) and trap shortcuts (expect 0) on each backend."""
    from dupe.envs.gym_env import DupeEnv
    from dupe.envs.server import REPLICAS
    from dupe.envs.tasks_medusa import TASKS

    def play(env, actions) -> float:
        env.reset()
        for a in actions:
            env.step(json.dumps({"method": a.method, "path": a.path, "body": a.body, "bind": a.bind}))
        return env.step('{"done": true}')[1]

    rows, bad = [], 0
    for tid, task in TASKS.items():
        cells = []
        for be in backends:
            env = DupeEnv(tid, backend="real") if be == "real" else DupeEnv(tid, backend="replica", replica=REPLICAS[be])
            sol = play(env, task.solution)
            traps = [play(env, t) for t in task.traps]
            ok = sol == 1.0 and all(t == 0.0 for t in traps)
            bad += be == "real" and not ok
            cells.append(f"{'ok' if ok else 'X'} (sol {sol:.0f}, traps {''.join(f'{t:.0f}' for t in traps)})")
        rows.append(f"| {tid} | " + " | ".join(cells) + " |")
        typer.echo(rows[-1])
    text = ("# Task verification: solution must earn 1, traps 0\n\n| task | " + " | ".join(backends) + " |\n|---|"
            + "---|" * len(backends) + "\n" + "\n".join(rows) + "\n")
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text)
    typer.echo(f"tasks invalid on the real app: {bad}  report: {report}")
    if bad:
        raise typer.Exit(1)


@app.command("trust-gap")
def trust_gap(trajectories: Path = typer.Option(Path("experiments/trust_gap/trajectories.jsonl")),
              episodes: Path = typer.Option(None, help="episodes.tsv with agent labels (4th column) for breakdowns."),
              report: Path = typer.Option(Path("experiments/reports/trust-gap.md"))) -> None:
    """Replay every agent trajectory on the real app and both simulations; compare verdicts."""
    from dupe.conform.trust_gap import load_agent_labels, run, summarize

    rows = run(trajectories, log=typer.echo, agents=load_agent_labels(episodes))
    text = summarize(rows)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text)
    (report.with_suffix(".jsonl")).write_text("\n".join(json.dumps(r.__dict__) for r in rows) + "\n")
    typer.echo(text + f"report: {report}")


@app.command("mutate-bench")
def mutate_bench(per_task: int = 12, seed: int = 0,
                 suite: str = typer.Option("core", help="core (26 hand-written), generated (template tasks) or all."),
                 tasks: list[str] = typer.Option([], help="Limit to these task ids (default: all)."),
                 results: Path = typer.Option(Path("experiments/mutate_bench/results.jsonl")),
                 report: Path = typer.Option(Path("experiments/reports/mutate-bench.md"))) -> None:
    """Token-free benchmark: mutate reference solutions, grade each trajectory on real app and simulations."""
    from dupe.conform.mutate import evaluate, summarize

    rows = evaluate(results, per_task, seed, tasks or None, log=typer.echo, suite=suite)
    text = summarize(rows, per_task, seed)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text)
    typer.echo(text + f"report: {report}")


@app.command()
def rescore(replica: list[Path] = typer.Option([], help="Simulator file(s) to score; name = file stem."),
            results: Path = typer.Option(Path("experiments/mutate_bench/results.jsonl")),
            per_task: int = 12, seed: int = 0,
            report: Path = typer.Option(Path("experiments/reports/rescore.md"))) -> None:
    """Score simulators against stored real-app verdicts in seconds; paired McNemar test vs the baselines."""
    from dupe.conform import rescore as rs

    rows = rs.load(results, per_task, seed)
    t0 = time.perf_counter()
    scores = rs.rescore(rows, {p.stem: p for p in replica}, log=typer.echo)
    text = rs.report(rows, scores)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text)
    typer.echo(text + f"({time.perf_counter() - t0:.1f}s, no real-app calls) report: {report}")


@app.command()
def medusa_seed_bodies(seed_id: str = "s1") -> None:
    """Record the real response bodies of the seed state, the templates for the dupe's full responses."""
    from dupe.adapters.medusa import MedusaDriver, record_seed_bodies

    typer.echo(f"saved {record_seed_bodies(MedusaDriver(), seed_id)}")


@app.command()
def conform_bodies(traces: list[Path] = typer.Argument(..., help="Recorded real traces (JSONL) with full responses."),
                   replica: Path = typer.Option(Path("src/dupe/replica/medusa_replica_v4.py")),
                   report: Path = typer.Option(Path("experiments/reports/bodies.md"))) -> None:
    """Compare full response bodies of a replica with recorded real ones, value by value."""
    from dupe.conform.bodies import score_files
    from dupe.conform.evaluate import load_replica_class

    text = score_files(load_replica_class(replica)(), traces).markdown(f"Response bodies: {replica.stem} vs real Medusa 2.24.1")
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text)
    typer.echo(text + f"report: {report}")


@app.command("speed-bench")
def speed_bench(budget: float = typer.Option(30.0, help="Seconds to spend on the real app (at least one pass over the core tasks)."),
                workers: list[int] = typer.Option([1, 2, 4, 8], help="Dupe process counts for the scaling test."),
                report: Path = typer.Option(Path("experiments/reports/speed.md"))) -> None:
    """Steps per second of the dupe vs the real app on the same correct episodes."""
    from dupe.conform.speed import run

    typer.echo(run(budget, workers, report, log=typer.echo) + f"report: {report}")


@app.command("tasks-export")
def tasks_export(out: Path = typer.Option(Path("tasks/medusa_s1.json"))) -> None:
    """Export the task suite as JSON (goal, difficulty, targeted rules, reference solution) for external pipelines."""
    from dupe.envs.tasks_medusa import HARD_RULES, TASKS

    def act(a):
        return {"method": a.method, "path": a.path, "body": a.body, **({"bind": a.bind} if a.bind else {})}

    data = {"app": "medusa", "app_version": "2.24.1", "seed": "s1",
            "symbols": ["o1", "o2", "li1", "li2", "p1", "p2", "pc1", "pc2", "loc1"],
            "rules": HARD_RULES,
            "tasks": [{"id": t.task_id, "goal": t.goal, "difficulty": t.difficulty, "targets": list(t.targets),
                       "reference_solution": [act(a) for a in t.solution], "trap_count": len(t.traps)}
                      for t in TASKS.values()]}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2) + "\n")
    typer.echo(f"{len(TASKS)} tasks -> {out}")


@app.command("serve-env")
def serve_env(port: int = 8765,
              trajectories: Path = typer.Option(Path("experiments/trust_gap"), help="Where finished episodes are logged.")) -> None:
    """HTTP server for task episodes on the dupe, the hand-written replica or the real app."""
    from dupe.envs.server import serve

    serve(port=port, trajectory_dir=trajectories)


@app.command("shrink")
def shrink_cmd(trace_file: Path, sequence_id: str,
               replica: Path = typer.Option(None, help="Replica to compare against (default: hand-written).")) -> None:
    """Minimize one diverging recorded sequence (re-runs real app + replica for each attempt)."""
    from dupe.conform.shrink import shrink
    from dupe.traces.record import read_jsonl

    t = next(t for t in read_jsonl(trace_file) if t.sequence_id == sequence_id)
    actions = [s.action for s in t.steps]
    _pair = functools.partial(_pair_signature, replica=replica)
    div, _, _ = _pair(actions)
    if div is None:
        typer.echo("no divergence when re-run (flaky or already fixed)")
        raise typer.Exit(1)
    runs = [0]

    def oracle(acts):
        runs[0] += 1
        d, _, _ = _pair(acts)
        return d.signature if d else None

    minimal = shrink(actions, oracle, div.signature, div.step)
    confirm, _, _ = _pair(minimal)
    typer.echo(f"signature: {div.signature}\nshrunk {len(actions)} -> {len(minimal)} actions in {runs[0]} pair runs; "
               f"replay confirms: {confirm is not None and confirm.signature == div.signature}")
    for a in minimal:
        typer.echo(f"  {a.method} {a.path} {json.dumps(a.body) if a.body else ''}")
    typer.echo(f"divergence detail:\n{confirm.detail if confirm else ''}")


if __name__ == "__main__":
    app()
