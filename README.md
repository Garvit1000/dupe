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

## Early results

First target: [Medusa](https://github.com/medusajs/medusa) (open-source commerce), order / payment / return workflows.

- A carefully hand-written simulation disagreed with the real app in **12 distinct ways**; 0 of 20 random
  test sequences matched all the way through.
- After 3 repair rounds, on 20 held-out sequences: **0% → 50%** fully matching, **32% → 78%** of steps
  matching before the first difference.

- The same 0% → 50% was reproduced with a blind repairer that saw only the per-round counterexamples.
- Training rewards agree between the real app and the dupe on all 5 checked task cases.

These are early numbers on one app and small test sets. They will be updated as the method matures.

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

Other commands: `dupe --help` (`golden`, `conform`, `shrink`, `repair`, `explore-compare`, `mutation-bench`).

## Roadmap

- [x] Real-app harness: seeded state, sub-second resets, read-only state observer
- [x] Differential comparison, minimal counterexamples, repair loop
- [x] Exploration benchmark with planted bugs
- [x] Gymnasium-style `reset` / `step` interface with state-verified rewards
- [x] Fixtures that survive a fresh rebuild of the app
- [ ] HTTP server for dupes
- [ ] Fully automated repair runs and a public fidelity benchmark
- [ ] More apps beyond commerce

## License

[Apache-2.0](LICENSE)
