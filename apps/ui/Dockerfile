# syntax=docker/dockerfile:1
# DokTok NG UI image: builds the (token-free) SPA and serves it via Caddy, which also reverse-proxies
# the API and injects the bearer token (mirroring the Vite dev proxy). Build context = repo root:
#   docker build -f apps/ui/Dockerfile -t doktok-ng-ui .
# TLS termination + hardened secret handling are layered on in #321 (DEVOPS-3).
FROM node:22-bookworm-slim AS build
# npm retry/timeout budget for slow registries; cached /root/.npm mount keeps the pnpm tarball local.
ENV npm_config_fetch_retries=5 \
    npm_config_fetch_retry_factor=2 \
    npm_config_fetch_retry_maxtimeout=120000 \
    npm_config_fetch_timeout=300000
WORKDIR /app
# Install pinned pnpm via npm into global bin instead of corepack: Corepack downloads pnpm outside
# the BuildKit cache mount on first invocation with a short timeout, failing builds offline/flaky WAN.
RUN --mount=type=cache,target=/root/.npm \
    npm install -g pnpm@11.9.0
# Manifests before source: the dependency install layer is cached as long as the lockfile/manifests
# don't change, and the pnpm store mount keeps downloads across builds (--prefer-offline skips
# metadata revalidation for cached packages while still fetching missing ones).
COPY pnpm-workspace.yaml package.json pnpm-lock.yaml ./
COPY apps/ui/package.json apps/ui/package.json
RUN --mount=type=cache,target=/root/.local/share/pnpm/store \
    pnpm install --frozen-lockfile --filter @doktok/ui --prefer-offline
# UI source is self-contained (no cross-package imports, single tsconfig): non-UI changes never
# invalidate the Vite build layer.
COPY apps/ui apps/ui
RUN pnpm --filter @doktok/ui build

FROM caddy:2-alpine AS runtime
COPY --from=build /app/apps/ui/dist /srv
COPY apps/ui/Caddyfile /etc/caddy/Caddyfile
COPY --chmod=0755 apps/ui/docker-entrypoint.sh /usr/local/bin/doktok-caddy-entrypoint.sh
ENTRYPOINT ["/usr/local/bin/doktok-caddy-entrypoint.sh"]
CMD ["run", "--config", "/tmp/caddy-runtime/Caddyfile", "--adapter", "caddyfile"]
EXPOSE 80
