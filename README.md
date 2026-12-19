<p align="center">
  <img src="assets/dupelabs-banner.png" alt="Dupe Labs" width="100%">
</p>

<h1 align="center">Dupe</h1>

<p align="center">
  <b>Fast, verified simulations of real software for training and evaluating AI agents.</b>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-ff6a13" alt="License: Apache 2.0"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-05050f" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/interface-Gymnasium-05050f" alt="Gymnasium interface">
  <img src="https://img.shields.io/badge/status-early%20development-8a8a94" alt="Status: early development">
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#results">Results</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#limitations">Limitations</a> ·
  <a href="#roadmap">Roadmap</a>
</p>

---

AI agents now issue refunds, change orders and update accounts. They need to practice thousands of times before they
touch a live system, and a simulation that is *slightly* wrong teaches the wrong habits.

Dupe builds an in-memory copy (a "dupe") of a real application and **measures how closely it matches the original**,
using the real application as the judge.

- **Verified.** In a 1,050-trajectory test, a frozen dupe gave the same pass/fail verdict as the real app 99.9% of the time.
- **Fast.** About 1,900 steps per second in one process, with resets in about 0.1 ms. On the same episodes that is roughly
  300x faster than the real app.
- **Built by an AI.** An AI model wrote dupes of three real apps from recordings alone. On stores it had never seen, all 1,300
  answers were identical to the real app's. [Check it yourself](#dupes-written-by-an-ai).
- **Realistic.** Responses are full Medusa objects, not stubs: 98.9% of bodies matched the real app in every value on
  recordings the dupe had never seen.
- **Reproducible.** Every episode starts from the same state, and the same seed gives the same IDs and timestamps.
- **Standard interface.** Gymnasium `reset` / `step`, or HTTP for any agent in any language.
- **Ready to use.** 176 tasks with rewards checked against the final state, not against a model's opinion.

Dupe is developed by **Dupe Labs**, an AI lab working on environments that agents can be trusted to learn from.

## Why fidelity matters

In [Medusa](https://github.com/medusajs/medusa), an open-source commerce platform, cancelling a paid order **refunds
the customer automatically**. A simulation that misses this teaches the agent to refund manually as well, so in
production the customer is refunded twice.

| Where agents practice | Behaves like the real app? | Fast to reset? | Easy to run in parallel? |
|---|---|---|---|
| Staging environment | Yes | No | No |
| Hand-written mocks | Unchecked | Yes | Yes |
| LLM-generated tool responses | Unchecked | Yes | Yes |
| **Dupe** | **Measured** | **Yes** | **Yes** |

## Quickstart

You need Docker and git. The simulation runs on its own; the real application is not required.

```bash
git clone https://github.com/dupelabs/dupe && cd dupe
docker compose -f docker-compose.dev.yml run --rm dev uv run --extra dev python
```

```python
import json
from dupe.envs import DupeEnv

env = DupeEnv("refund_damaged_item")
obs, info = env.reset(seed=0)
print(json.loads(obs)["task"])          # the goal, in plain English

obs, reward, terminated, truncated, info = env.step(json.dumps(
    {"method": "POST", "path": "/admin/payments/{p1}/capture", "body": {}}))
print(json.loads(obs)["last_response"]) # {'status': 200, ...}

obs, reward, terminated, truncated, info = env.step('{"done": true}')
print(reward)                           # 0.0: the refund and the return are still missing
```

Serve episodes over HTTP instead:

```bash
docker compose -f docker-compose.dev.yml run --rm -p 8765:8765 dev uv run --extra dev dupe serve-env
```

```bash
curl -X POST localhost:8765/episodes -d '{"task": "refund_damaged_item"}'
```

<details>
<summary><b>Reproduce the checks against the real application</b></summary>

<br>

This boots Medusa 2.24.1 from zero, builds a seed state through real checkouts and runs the end-to-end checks.

```bash
git clone https://github.com/medusajs/dtc-starter apps/medusa/store
git -C apps/medusa/store checkout dc969e21f053bd373ded1628b06f10cb7ffbbb3f
bash scripts/e2e_medusa.sh --fresh
```

</details>

## Results

### Dupes written by an AI

The `dupe` builder records a real app, choosing the requests that teach the most. An AI model (Claude) gets those recordings,
the starting data and the test results, and writes the dupe from an empty file. It was told to use nothing outside that folder, and its
commands were checked afterwards. It has no access to the app, its source code or its documentation.

The exam is a new store with other data, recorded from the real app, never shown to the writer and opened once:

| App | What it is | Full answers identical | Strict tests passed | Same exam before the repair round |
|---|---|---|---|---|
| [listmonk](https://github.com/knadh/listmonk) 6.2.0 | Newsletters | **400/400** | 188/188 | no repair needed |
| [Vikunja](https://github.com/go-vikunja/vikunja) 2.9.1 | To-do lists | **400/400** | 225/225 | 174/225 |
| [Medusa](https://github.com/medusajs/medusa) 2.24.1 | Online shop | **500/500** | 340/353 | 64/362 |

| App | Recorded requests it learned from | Lines of code | Writing time | Tokens, about |
|---|---|---|---|---|
| listmonk | 1,500 | 408 | 3 min | 175,000 |
| Vikunja | 2,550 | 420 | 7 min | 211,000 |
| Medusa | 5,260 | 837 | 17 min | 256,000 |

*An answer is identical when every value matches, apart from generated times and random IDs. A strict test also compares the
status, the error and the changed database rows.*

Run the exams yourself. They replay recordings, so no real app is needed:

```bash
docker compose -f docker-compose.dev.yml run --rm dev uv run --extra dev dupe exam vikunja   # or listmonk, medusa
```

- **A perfect score on familiar data means little.** Vikunja and Medusa first passed every hidden test on the stores they were
  trained on, then failed on a new one: Vikunja's dupe had to guess who a project is shared with, and Medusa's had never seen
  a decimal price. Each got recordings of that failure and one more round, and was then examined on yet another store.
- **Medusa's 13 missed tests** are one case. Medusa leaves a deleted row beside the live one, and our database reader picked the
  deleted one. On the real app the live row agrees with the dupe, but we count the tests as scored. Nine more tests were set
  aside because shortening the recording broke them; the dupe is right in the full recording.
- **What this does not show.** The dupes cover the 16 to 18 kinds of request we recorded, not whole apps. All three apps are open
  source, so the model may know them from training.

### The reference dupe

The sections below are about dupe v4, the default for training and evaluating agents. It was written by hand and repaired
against the real app. It covers Medusa 2.24.1: order, payment and return workflows. Every verdict is graded by the **real application**.

### Fidelity

Does the simulation judge an agent the same way the real app does? We generate trajectories without any LLM calls:
correct solutions, known traps, and seeded mutations of both (dropped, duplicated, reordered, retargeted or extra
steps, changed amounts). Each one runs on the real app and on each simulation.

**1,050 trajectories over 150 generated tasks, with dupe v3 frozen beforehand** (real pass rate 41%):

| Simulation | Agrees with real app | False pass | False fail | Crashes | Cohen's κ |
|---|---|---|---|---|---|
| Hand-written simulation | 93.0% (977/1050) | 34 | 39 | 17 | 0.86 |
| Dupe v2 (after the repair loop) | 94.6% (993/1050) | 52 | 5 | 17 | 0.89 |
| **Dupe v3 (frozen before this test)** | **99.9% (1049/1050)** | **0** | **1** | **0** | **1.00** |

*False pass: the simulation says the agent succeeded and the real app says it failed. McNemar exact test on the same
trajectories: v3 vs hand-written p = 4×10⁻²², v3 vs v2 p = 3×10⁻¹⁷.*

- **What was new to v3:** the mutated trajectories and all real-app verdicts. The task templates were written by the
  same author as v3, and each task's reference solution had been run on v3 offline (all passed) before the test.
- **What the one miss taught us:** while an order change is active (such as receiving a return), total refunds may not
  exceed the value of the confirmed return requests. Direct probes confirmed it: 20 is allowed, 21 is rejected.
- **Dupe v4, the default,** adds that rule and agrees on all 1,440 stored trajectories (these 1,050 plus 390 on the 26
  core tasks). That includes the case it was fixed on, so v3's 99.9% remains the fair headline.

### Response bodies

Do the dupe's answers look like the real app's? Every value in a response is compared: keys, amounts, statuses, texts, and
whether IDs point to the same things. A body counts only if all of it matches.

| Recordings from the real app | Bodies matching in every value |
|---|---|
| **18 sequences recorded after the code was frozen** | **98.9% (264/267)** |
| The recordings used to build and fix it | 100% |

The three misses had one cause (a partly received return), since fixed. Covered: the order, payment and return actions, plus
`GET` for orders, order previews, payments, returns and stock locations. `GET` query options such as `fields` are not modelled
and return an explicit 501.

**What this turned up.** If a paid order has an open return, Medusa 2.24.1 rejects `cancel` with a 400 error, but it has
already refunded the customer in full, and the order's own totals do not show the refund. An agent that believes the error
acts on a wrong picture of the order. The dupe reproduces this.

### Real agents

Claude Haiku, Sonnet and Opus played 20 episodes of 10 hard tasks on dupe v4, told only that they were operating a store's API.
Every episode was then replayed, action for action, on the real app.

| | Verdict agrees with real app | Wrongly failed | Wrongly passed |
|---|---|---|---|
| Hand-written simulation | 13/20 | 7 | 0 |
| **Dupe v4** | **20/20** | **0** | **0** |

Of the 187 responses the agents received, 182 matched the real app in every value; the other five shared one wrong field, since
fixed. All 20 episodes were correct on the real app, so this round shows that v4 does not fail good agents, but says little
about catching bad ones. The trajectory benchmark above covers that.

### Speed

The same 26 correct episodes, run one at a time through the same interface, all earning full reward on both systems:

| | Real app | Dupe v4 | Ratio |
|---|---|---|---|
| **Steps per second, full episodes** | **5.8** | **1,900** | **~330x** |
| Steps per second, app calls only | 9.7 | 3,224 | ~330x |
| One call, median | 85 ms | 0.38 ms | ~225x |
| One reset, median | 258 ms | 0.12 ms | ~2,250x |

Dupes also run side by side: 8 processes reached about 8,900 steps per second in total.

*Measured on one laptop. Full episodes include resets and reward checks, and leave out the time our harness waits for
the real app's background work (with it, the real app does 1.9 steps per second). The real app's speed varied between
3.3 and 5.8 steps per second across runs; the table uses its fastest run. The dupe runs inside the caller's process while
the real app is called over HTTP and in development mode, which may be slower than production. Reproduce with `dupe speed-bench`.*


<details>
<summary><b>Earlier results: the repair loop and LLM agents on v2</b></summary>

<br>

- **Repair loop.** A carefully hand-written simulation disagreed with the real app in 12 distinct ways, and 0 of 20
  random test sequences matched all the way through. After 3 repair rounds, on 20 held-out sequences, full matches went
  from **0% to 50%** and steps before the first difference from **32% to 78%**. A blind repairer that saw only
  per-round counterexamples reproduced the same 0% to 50%.
- **LLM agents on earlier versions** (Claude Haiku, Sonnet and Opus), every episode replayed on the real app. On 40 standard
  episodes the hand-written simulation got 2 verdicts wrong and dupe v2 none; on 36 hard episodes, 4 and 3. All of v2's
  wrong verdicts came from one rule, which v3 models.

</details>

## How it works

```mermaid
flowchart LR
    A[Action sequences] --> R[Real app<br>isolated instance]
    A --> D[Dupe<br>in memory]
    R --> C{Compare status, errors<br>and database changes}
    D --> C
    C -- differs --> S[Shrink to the<br>smallest example]
    S --> F[Repair the rules]
    F --> D
    C -- matches --> M[Fidelity score<br>on held-out tests]
```

1. **Run** the same actions on the real app, in an isolated test instance, and on the dupe.
2. **Compare** status codes, errors and changes to the tracked database tables, step by step.
3. **Shrink** each difference to the smallest sequence that reproduces it.
4. **Repair** the dupe's rules and check that nothing else broke.
5. **Score** the result on sequences the repair never saw.

### Commands

| Command | What it does |
|---|---|
| `dupe conform` | Replay recorded real behaviour on a simulation and report differences |
| `dupe conform-bodies` | Compare full responses with recorded real ones, value by value |
| `dupe record` | Record the real app, choosing requests where most can be learned |
| `dupe build-init`, `build-check`, `build-submit` | Prepare a writer's folder, test its dupe, decide whether it is accepted |
| `dupe exam` | Score an AI-built dupe on a store its writer never saw |
| `dupe shrink` | Reduce a failing sequence to a minimal example |
| `dupe repair` | Run the model-driven repair loop |
| `dupe mutate-bench` | Generate trajectories and grade them on the real app |
| `dupe rescore` | Grade any simulation against verdicts stored by `mutate-bench`, with no real-app calls |
| `dupe speed-bench` | Compare the speed of the dupe and the real app |
| `dupe tasks-export` | Export the core tasks as JSON |
| `dupe serve-env` | Serve episodes over HTTP |

Run `dupe --help` inside the dev container for the full list.

### Repository layout

```
src/dupe/
  adapters/   connection to the real application
  replica/    the simulations (v4 is the default)
  conform/    comparison, shrinking, benchmarks
  synth/      repair loop
  explore/    recorder that picks the next request
  build/      the dupe builder: writer's folder, tests, acceptance
  envs/       tasks, Gymnasium environment, HTTP server
apps/<app>/   medusa, listmonk, vikunja: setup, starting data, AI-built dupe (dupe.py) and its exam
tests/        unit tests and recorded golden sequences
```

## Limitations

- Three applications and a scoped set of requests in each. Tasks with rewards exist for Medusa only.
- The v4 results are from one store. On a second store that v4 was never adjusted for (other prices, quantities and stock,
  an order with two products), 82% of 542 responses matched in every value. The causes are few, such as a missing
  "not enough stock" rule. The AI-built Medusa dupe does not have this gap.
- `GET` query options (`fields`, filters, paging) and other routes are not modelled, so an agent that explores beyond the
  covered workflows can tell a dupe from the real app.
- Choosing which requests and database tables of an app matter is still done by hand, and so are the starting stores.
- We have not yet shown that training on a dupe improves an agent on the real app.

## Roadmap

- [x] Real-app harness with sub-second resets
- [x] Differential testing, minimal counterexamples and a repair loop
- [x] Gymnasium environment and HTTP episode server
- [x] 176 tasks and 1,440 trajectories graded by the real app
- [x] Realistic, reproducible IDs
- [x] Speed benchmark
- [x] Full response bodies, compared value by value
- [ ] `GET` query options
- [x] Two applications outside commerce
- [x] Dupes written by an AI from recordings
- [ ] Choosing an app's requests and starting data automatically
- [ ] Tasks and rewards for the AI-built dupes
- [ ] DupeBench: a public fidelity benchmark for simulations
- [ ] Evidence that training on a dupe transfers to the real app

## Contributing

Issues and pull requests are welcome. Useful places to start are a behaviour the dupe gets wrong (include the action
sequence) and suggestions for the next application. Run the tests before opening a pull request:

```bash
docker compose -f docker-compose.dev.yml run --rm dev uv run --extra dev pytest
```

## Citation

```bibtex
@software{dupe2026,
  title  = {Dupe: Verified Simulations of Real Software for AI Agents},
  author = {{Dupe Labs}},
  year   = {2026},
  url    = {https://github.com/dupelabs/dupe}
}
```

## License

[Apache 2.0](LICENSE). Medusa, listmonk and Vikunja are separate projects with their own licenses; Dupe is not affiliated with them.
