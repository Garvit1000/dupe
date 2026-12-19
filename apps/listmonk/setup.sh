#!/bin/bash
# Fresh listmonk with an API user whose token is known (local test instance only). Run once; then: dupe app-base listmonk
set -euo pipefail
cd "$(dirname "$0")"
docker compose down -v; docker compose up -d
until curl -sf localhost:9100/health >/dev/null; do sleep 1; done
JAR=$(mktemp); URL=http://localhost:9100
NONCE=$(curl -s -c "$JAR" $URL/admin/login | sed -n 's/.*name="nonce" value="\([^"]*\)".*/\1/p')
curl -sf -b "$JAR" -c "$JAR" -o /dev/null --data-urlencode username=admin --data-urlencode password=dupe-local-only --data-urlencode "nonce=$NONCE" $URL/admin/login
curl -sf -o /dev/null -b "$JAR" -X POST $URL/api/users -H 'Content-Type: application/json' \
  -d '{"username":"dupe","name":"dupe","type":"api","status":"enabled","password_login":false,"user_role_id":1}'
HASH=$(printf 'dupe-local-only-token' | sha256sum | cut -d' ' -f1)
docker compose exec -T db psql -q -U listmonk -c "UPDATE users SET password='$HASH' WHERE username='dupe'"
docker compose restart app
until curl -sf -H 'Authorization: token dupe:dupe-local-only-token' $URL/api/lists >/dev/null; do sleep 1; done
echo "listmonk is ready"
