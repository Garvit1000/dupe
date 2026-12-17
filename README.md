# Dupe

**Lightweight, verified simulations of real software, so AI agents can practice before they touch the real thing.**

> Status: early development. One reference app (Medusa) works end to end; APIs will change.

---

## The problem

AI agents now do real work inside apps: issuing refunds, changing orders, updating accounts. Before an agent is
trusted with that, it has to practice thousands of times, and it can't practice on the live system.

The usual options each fall short:

| Where agents practice today | Behaves like the real app? | Fast and resettable? | Runs thousands of times in parallel? |
|---|---|---|---|
| Staging / test environment | Yes | No | No |
| Hand-written mocks | Unchecked | Yes | Yes |
| LLM-generated tool responses | Unchecked | Yes | Yes |

A simulation that is *slightly* wrong is worse than it looks: the agent learns the wrong rules. For example, in a real
open-source store, cancelling a paid order **refunds the customer automatically**. A simulation that misses this
teaches the agent to refund manually, so in production the customer gets refunded twice.

## What Dupe does

Dupe builds a fast simulation (a "dupe") of your app **and proves how closely it matches the real one**:

1. Runs the same actions on the real app (in an isolated test environment) and on the dupe
2. Compares responses, errors and every database change, step by step
3. Shrinks each difference to the smallest sequence that reproduces it
4. Repairs the dupe's rules and re-checks that nothing else broke
5. Reports a fidelity score, measured on tests the repair never saw

The real app stays the reference. The dupe is what agents train and get evaluated on: in memory, deterministic,
resettable in milliseconds.

## Results

First target: [Medusa](https://github.com/medusajs/medusa) 2.24.1 (open-source commerce), order / payment / return
workflows. Every number below is graded by the **real app**, not by a model.

### Does the simulation judge agents the same way the real app does?

We generate agent trajectories without any LLM calls: correct solutions for each task, known traps, and seeded
mutations of them (dropped, duplicated, reordered, retargeted or extra steps, changed amounts). Each trajectory runs on
the real Medusa and on each simulation, and we compare the pass/fail verdicts.

**Out-of-sample test: 1,050 trajectories over 150 generated tasks that the dupe had never seen** (real pass rate 41%):

| Simulation | Agrees with real app | Says pass, real says fail | Says fail, real says pass | Crashes | Cohen's κ |
|---|---|---|---|---|---|
| Hand-written simulation | 93.0% (977/1050) | 34 | 39 | 17 | 0.86 |
| Dupe v2 (after automated repair) | 94.6% (993/1050) | 52 | 5 | 17 | 0.89 |
| **Dupe v3 (frozen before this test)** | **99.9% (1049/1050)** | **0** | **1** | **0** | **1.00** |

- The difference is not chance: McNemar exact test on the same trajectories, v3 vs hand-written p = 4×10⁻²², v3 vs v2
  p = 3×10⁻¹⁷.
- The one remaining miss exposed a real Medusa rule nobody had written down: while a return is open, a refund may not
  exceed the value of the returned items (20 allowed, 21 rejected; confirmed by direct probes). Dupe v4 adds it and
  agrees on **all 1,440 trajectories** (these 1,050 plus 390 on the 26 core tasks), all golden sequences, with 0 crashes.
  The fair headline is v3's 99.9% on unseen tasks; v4's 100% includes the case it was fixed on.
- Re-grading any simulation against the stored real-app verdicts takes about a minute for 1,050 trajectories and makes
  no calls to the real app (`dupe rescore`).

### Earlier results

- A carefully hand-written simulation disagreed with the real app in **12 distinct ways**; 0 of 20 random test
  sequences matched all the way through. After 3 repair rounds, on 20 held-out sequences: **0% → 50%** fully
  matching, **32% → 78%** of steps matching before the first difference. A blind repairer that saw only per-round
  counterexamples reproduced the same 0% → 50%.
- Real LLM agents (Claude Haiku, Sonnet and Opus), every episode replayed on the real app: on 40 standard episodes
  the hand-written simulation got 2 verdicts wrong and dupe v2 none; on 36 hard episodes, 4 and 3. All of dupe v2's
  wrong verdicts came from one rule (refunding during an open return request), which v3 models.

Caveats: one app, one seed state, a scoped set of workflows. More apps are next.

## Quickstart

Needs Docker and git. All Python runs inside a dev container.

```bash
git clone https://github.com/Garvit1000/dupe && cd dupe

# reference app: Medusa 2.24.1 starter, pinned
git clone https://github.com/medusajs/dtc-starter apps/medusa/store
git -C apps/medusa/store checkout dc969e21f053bd373ded1628b06f10cb7ffbbb3f

# boot Medusa from zero, build a seed through real checkout, and run every check
bash scripts/e2e_medusa.sh --fresh
```

Use a dupe as a training environment:

```python
from dupe.envs import DupeEnv

env = DupeEnv("refund_damaged_item")          # or backend="real" for the live app
obs, info = env.reset()
obs, reward, terminated, truncated, info = env.step(
    '{"method": "POST", "path": "/admin/payments/{p1}/capture", "body": {}}')
```

Other commands: `dupe --help`. Main ones: `golden`, `conform`, `shrink`, `repair` (find and fix differences);
`mutate-bench` (token-free trajectories graded on the real app); `rescore` (grade any simulation against stored
real-app verdicts); `tasks-verify`, `tasks-export`; `serve-env` (HTTP episode server).

## Roadmap

- [x] Real-app harness: seeded state, sub-second resets, read-only state observer
- [x] Differential comparison, minimal counterexamples, repair loop
- [x] Exploration benchmark with planted bugs
- [x] Gymnasium-style `reset` / `step` interface with state-verified rewards
- [x] Fixtures that survive a fresh rebuild of the app
- [x] HTTP episode server for dupes
- [x] Token-free benchmark: 176 tasks (26 hand-written + 150 generated), 1,440 trajectories graded by the real app
- [x] Paired statistics (Cohen's κ, Wilson intervals, McNemar) and offline re-grading
- [ ] Realistic IDs in dupes (agents should not be able to tell they are in a simulation)
- [ ] Fully automated repair runs and a public fidelity benchmark
- [ ] More apps beyond commerce

## License

[Apache-2.0](LICENSE)
