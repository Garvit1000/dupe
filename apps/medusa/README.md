# Medusa v2 reference app

Source: official guide https://docs.medusajs.com/learn/installation/docker (read 2026-12-16).

## Facts from the guide

- Requires Node.js >= 22.22.0. Docker image `node:22-alpine`, so the host Node version does not matter.
- Starter repo: https://github.com/medusajs/dtc-starter (pnpm monorepo: `apps/backend`, `apps/storefront`).
- Services: `postgres:15-alpine` (db `medusa-store`, user/pass `postgres`), `redis:7-alpine`, and the backend on port 9000 (admin UI at `/app`, health check at `/health`).
- The startup script runs `pnpm medusa db:migrate`, then `pnpm seed`, then `pnpm dev`. Shell scripts must use **LF** line endings (watch for this on Windows).
- Admin user: `docker compose exec medusa sh -c "cd /server/apps/backend && pnpm medusa user -e <email> -p <password>"`

## Verified locally (2026-12-16)

- Pinned: dtc-starter commit `dc969e21f053bd373ded1628b06f10cb7ffbbb3f`, Medusa **2.24.1**.
- Start: `docker compose up -d --build`. Healthy after about 65 s. RAM: medusa about 1.7 GB, postgres about 70 MB.
- Gotchas: the DB URL needs `?sslmode=disable`; `db:migrate:search` must run before seeding. The demo seed's final search re-ingest still fails on 2.24.1, but all products are created, so it is treated as non-fatal.
- Seed state: 54 products, 1 region (Europe, EUR), payment provider `pp_system_default`, **0 orders** (orders must be created by Dupe's seeding).
- Admin login: `POST /auth/user/emailpass` returns a bearer token (local-only credentials are in docker-compose.yml).
- Success check: `GET /admin/products` returns 200. Failure checks: `POST /admin/orders/<missing>/cancel` returns 404 `not_found`; an admin call without a token returns 401.
- Generated IDs look like `prod_01M9YE5N...` (prefix + ULID), which matches `traces/canonical.py`.

## Dupe plan

1. Clone the starter into `apps/medusa/store/` (git-ignored) and pin the commit.
2. Run **backend only**; the storefront is not needed (it saves RAM on a 13 GB machine).
3. Reset by cloning a Postgres template database taken after seeding, plus a Redis flush.
4. Scope: orders, payments (the local "system" payment provider only), fulfillments, returns, inventory.
5. Verify the exact admin API routes against the pinned version before writing any sequences.
