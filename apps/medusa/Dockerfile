# Medusa backend image for Dupe. Build context: apps/medusa/store (pinned dtc-starter).
FROM node:22-alpine

WORKDIR /server
RUN npm install -g pnpm@10.11.1

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json .npmrc ./
COPY apps/backend/package.json ./apps/backend/
COPY apps/storefront/package.json ./apps/storefront/
RUN pnpm install --frozen-lockfile --filter @dtc/backend...

COPY apps/backend ./apps/backend

WORKDIR /server/apps/backend
EXPOSE 9000
