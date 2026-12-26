# Shared Node toolchain for both local development and production builds.
FROM node:26-alpine AS frontend-dependencies
WORKDIR /app
ENV NODE_ENV=development

COPY package.json ./
RUN npm install --no-audit --no-fund

COPY index.html tsconfig.json vite.config.ts ./
COPY src ./src

# Explicit development target: this is the workflow from the supplied Dockerfile.
FROM frontend-dependencies AS development
ENV NODE_ENV=development
EXPOSE 5173
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0", "--strictPort"]

# Production build: Vite embeds this public API URL into the static bundle.
FROM frontend-dependencies AS build
ARG VITE_API_BASE_URL
ARG VITE_WS_BASE_URL=""
RUN test -n "$VITE_API_BASE_URL" \
    && npm run build

# Static, unprivileged runtime. No Node/npm toolchain is shipped in this image.
FROM nginx/nginx-unprivileged:1.31.11-alpine3.24 AS runtime
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build --chown=101:101 /app/dist/ /usr/share/nginx/html/

USER 101:101
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
