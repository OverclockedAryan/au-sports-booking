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
# Any nginx.conf that replaces the image's own (issue #9) must keep exactly that: listen 8080,
# pid and every *_temp_path under /tmp, and no `user` directive -- see deploy/nginx/conf.d/default.conf.
FROM nginx/nginx-unprivileged:1.31-alpine
# Alpine security fixes published since the base image was built. The five nginx.org packages
# (nginx, nginx-module-xslt/-geoip/-image-filter/-njs) stay untouched so Alpine's own nginx build
# can never replace them. --ignore takes ONE glob: never pass package names on this command line,
# apk would read them as upgrade *targets* and skip everything else.
USER root
RUN apk upgrade --no-cache --ignore 'nginx*'
COPY deploy/nginx/conf.d/default.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
USER 101
EXPOSE 8080
