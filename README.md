# Dupe

**Lightweight, verified simulations of real software, so AI agents can practice before they touch the real thing.**

> Status: early development. The code is being cleaned up and will land here in small steps.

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

These are early numbers on one app and small test sets, and the repairs were done interactively, not blind.
They will be updated as the method matures.

## Roadmap

- [x] Real-app harness: seeded state, sub-second resets, read-only state observer
- [x] Differential comparison, minimal counterexamples, repair loop
- [x] Exploration benchmark with planted bugs
- [ ] Gymnasium-style `reset` / `step` interface and HTTP server for dupes
- [ ] Blind, automated repair runs and a public fidelity benchmark
- [ ] More apps beyond commerce

## License

[Apache-2.0](LICENSE)
