FROM node:22-alpine AS build

RUN corepack enable
WORKDIR /app

COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile

COPY frontend/ ./
ARG APP_RELEASE=unknown
RUN VITE_APP_RELEASE="$APP_RELEASE" pnpm build

FROM nginxinc/nginx-unprivileged:1.29-alpine

USER root
COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
COPY --chmod=755 frontend/check-frontend.sh /usr/local/bin/check-frontend

RUN sed -i 's|http://127\.0\.0\.1|http://127.0.0.1:8080|g' /usr/local/bin/check-frontend \
    && find /usr/share/nginx/html -type d -exec chmod 755 {} + \
    && find /usr/share/nginx/html -type f -exec chmod 644 {} +

USER 101

EXPOSE 8080

HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD /usr/local/bin/check-frontend
