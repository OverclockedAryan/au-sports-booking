# syntax=docker/dockerfile:1
# Build context = repository root (see docker-compose.yml).
FROM node:24-alpine AS build
RUN corepack enable
WORKDIR /app
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN --mount=type=cache,target=/root/.local/share/pnpm/store \
    pnpm install --frozen-lockfile
COPY frontend/ ./
ARG VITE_API_BASE_URL=/api
ARG VITE_USE_MOCKS=false
ARG VITE_GOOGLE_CLIENT_ID=
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL \
    VITE_USE_MOCKS=$VITE_USE_MOCKS \
    VITE_GOOGLE_CLIENT_ID=$VITE_GOOGLE_CLIENT_ID
RUN pnpm build

# 1.30 is nginx's current stable line; 1.28 images are no longer rebuilt (Trivy, #108).
# The official unprivileged variant listens on 8080 and keeps nginx's PID/temp files in /tmp.
FROM nginx/nginx-unprivileged:1.30-alpine
# Alpine security fixes published since the base image was built. The nginx packages come from
# nginx.org and are left alone, so Alpine's own nginx build can never replace them.
USER root
RUN apk upgrade --no-cache --ignore $(apk info | grep '^nginx')
COPY deploy/nginx/conf.d/default.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
USER 101
EXPOSE 8080
