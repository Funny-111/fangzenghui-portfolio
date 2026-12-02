FROM node:22-slim AS build
WORKDIR /srv
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm exec tsc -b && pnpm exec vite build --configLoader runner
FROM nginx:alpine
COPY docker/saas/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /srv/dist /usr/share/nginx/html
