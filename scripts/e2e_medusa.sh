#!/usr/bin/env bash
# End-to-end check of Dupe against real Medusa 2.24.1. Run from the repo root:
#   scripts/e2e_medusa.sh           # reuse the running Medusa and existing snapshots
#   scripts/e2e_medusa.sh --fresh   # wipe Medusa, boot from zero, rebuild base + seed (about 3 minutes extra)
# Each stage prints PASS/FAIL; the script exits non-zero if any required stage fails.
set -uo pipefail
cd "$(dirname "$0")/.."

MEDUSA="docker compose -f apps/medusa/docker-compose.yml"
DUPE="docker compose -f docker-compose.dev.yml run --rm -T dev uv run --quiet --extra dev dupe"
PSQL="$MEDUSA exec -T postgres psql -U postgres -d postgres -Atc"
FAILED=0
pass() { printf '  PASS  %s\n' "$1"; }
fail() { printf '  FAIL  %s\n' "$1"; FAILED=1; }
step() { printf '\n== %s\n' "$1"; }

step "0. prerequisites"
docker info >/dev/null 2>&1 && pass "docker is running" || { fail "docker is not running (start Docker Desktop)"; exit 1; }
[ -d apps/medusa/store ] && pass "medusa starter present" || { fail "clone medusajs/dtc-starter into apps/medusa/store (see apps/medusa/README.md)"; exit 1; }

if [ "${1:-}" = "--fresh" ]; then
  step "1. fresh boot (wipes local Medusa data)"
  $MEDUSA down -v >/dev/null 2>&1
  $MEDUSA up -d --build >/dev/null 2>&1 || { fail "medusa failed to start"; exit 1; }
else
  step "1. boot"
  $MEDUSA up -d >/dev/null 2>&1 || { fail "medusa failed to start"; exit 1; }
fi
for i in $(seq 1 60); do curl -sf http://localhost:9000/health >/dev/null && break; sleep 5; done
curl -sf http://localhost:9000/health >/dev/null && pass "medusa healthy" || { fail "medusa not healthy after 5 minutes"; exit 1; }

step "2. snapshots"
# One-time migration from the project's old name.
for old in envforge_base envforge_seed_s1; do
  new="dupe_${old#envforge_}"
  if [ "$($PSQL "select 1 from pg_database where datname='$old'")" = "1" ] && [ -z "$($PSQL "select 1 from pg_database where datname='$new'")" ]; then
    $PSQL "ALTER DATABASE $old RENAME TO $new" >/dev/null && pass "renamed snapshot $old -> $new"
  fi
done
if [ -z "$($PSQL "select 1 from pg_database where datname='dupe_base'")" ]; then
  $DUPE medusa-base >/dev/null && pass "base snapshot created" || fail "base snapshot"
else
  pass "base snapshot exists"
fi
if [ -z "$($PSQL "select 1 from pg_database where datname='dupe_seed_s1'")" ] || [ "${1:-}" = "--fresh" ]; then
  $DUPE medusa-seed --seed-id s1 >/dev/null && $DUPE medusa-seed-state --seed-id s1 >/dev/null \
    && $DUPE medusa-seed-bodies --seed-id s1 >/dev/null \
    && $DUPE medusa-seed --seed-id s2 >/dev/null && $DUPE medusa-seed-state --seed-id s2 >/dev/null \
    && $DUPE medusa-seed-bodies --seed-id s2 >/dev/null \
    && $DUPE seed-facts medusa --seed-id s1 >/dev/null && $DUPE seed-facts medusa --seed-id s2 >/dev/null \
    && pass "seeds s1 and s2 built (2 orders via real checkout)" || fail "seed s1"
else
  pass "seed s1 exists"
fi

step "3. unit tests"
out=$(docker compose -f docker-compose.dev.yml run --rm -T dev uv run --quiet --extra dev pytest -q 2>&1 | tail -1)
echo "$out" | grep -q " passed" && ! echo "$out" | grep -q "failed" && pass "pytest: $out" || fail "pytest: $out"

step "4. reset determinism (10 resets, state dirtied in between)"
out=$($DUPE reset-check --seed-id s1 --n 10 2>&1)
echo "$out" | grep -q "distinct canonical states: 1 " && pass "$(echo "$out" | tail -1)" || fail "$out"

step "5. golden sequences replay identically on the real app"
out=$($DUPE golden check 2>&1)
[ $? -eq 0 ] && pass "7/7 golden sequences match their fixtures" || fail "$out"

step "6. replica fidelity (informational)"
if [ -f experiments/traces/random_seed1.jsonl ]; then
  $DUPE conform --traces experiments/traces/random_seed1.jsonl --no-golden-fixtures \
    --report experiments/reports/e2e-holdout-handwritten.md 2>&1 | grep -E "Sequences:|Steps executed" | sed "s/^/  hand-written: /"
  $DUPE conform --traces experiments/traces/random_seed1.jsonl --no-golden-fixtures \
    --replica src/dupe/replica/medusa_replica_repaired.py \
    --report experiments/reports/e2e-holdout-repaired.md 2>&1 | grep -E "Sequences:|Steps executed" | sed "s/^/  repaired:     /"
else
  echo "  (holdout recordings not present; record them with: dupe explore-random --n 20 --seed 1)"
fi
$DUPE conform --replica src/dupe/replica/medusa_replica_repaired.py --report experiments/reports/e2e-golden-repaired.md 2>&1 \
  | grep -q "fully agreeing: 7 (100%)" && pass "repaired replica matches all golden sequences" || fail "repaired replica vs goldens"

step "7. exploration benchmark (offline, informational)"
$DUPE mutation-bench --budget 200 --seeds 3 --report experiments/reports/e2e-mutation-bench.md 2>&1 | grep -E "^\| (random|coverage)" | sed "s/^/  /"

printf '\n'
[ $FAILED -eq 0 ] && echo "E2E RESULT: PASS" || echo "E2E RESULT: FAIL"
exit $FAILED
