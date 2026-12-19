#!/bin/bash
# Fresh Vikunja with two users (local test instance only). Run once; then: dupe app-base vikunja
set -euo pipefail
cd "$(dirname "$0")"
docker compose down -v; docker compose up -d
URL=http://localhost:3456/api/v1
until curl -sf $URL/info >/dev/null; do sleep 1; done
for U in dupeadmin mia; do
  curl -sf -o /dev/null -X POST $URL/register -H 'Content-Type: application/json' -d "{\"username\":\"$U\",\"email\":\"$U@dupe.local\",\"password\":\"dupe-local-only\"}"
done
echo "Vikunja is ready"
