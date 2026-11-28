# syntax=docker/dockerfile:1
# Build context: web/. The generated API types (src/api/schema.d.ts) are committed, so the image
# builds without the backend sources. `npm run check:api` (run by `make check`) guards the drift.

FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# Type check + production bundle into /app/dist.
RUN npm run build

# Unprivileged nginx: runs as a non-root user and listens on 8080.
FROM nginxinc/nginx-unprivileged:alpine
# Where the backends live. The entrypoint renders the template below with these values
# (envsubst), so a deployment can point the proxy elsewhere without rebuilding the image.
# MOCK_CONTROL_KEY is empty by default, which keeps /mock-control/ closed (see the template).
ENV CORE_API_UPSTREAM=http://core-api:8000 \
    ASSISTANT_UPSTREAM=http://assistant:8100 \
    UPSTREAM_HOST_HEADER=\$http_host \
    MOCK_CONTROL_UPSTREAM=http://provider-mock:4011/ \
    MOCK_CONTROL_KEY=""
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
