# CI overrides the registry to use Docker's official images on ECR Public.
ARG BASE_IMAGE_REGISTRY=docker.io/library
FROM ${BASE_IMAGE_REGISTRY}/node:24-alpine AS frontend-build
WORKDIR /app/frontend
RUN corepack enable && corepack prepare pnpm@11.9.0 --activate
COPY frontend/package.json frontend/pnpm-lock.yaml ./
COPY frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/tsconfig.json ./
COPY frontend/src ./src
COPY frontend/scripts ./scripts
COPY frontend/static ./static
RUN pnpm run build

FROM ${BASE_IMAGE_REGISTRY}/python:3.13-slim
ARG MELODARR_VERSION=development
WORKDIR /app
COPY backend/requirements.txt .
RUN apt-get update \
    && apt-get install --no-install-recommends --yes passwd \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 1000 melodarr \
    && useradd \
        --no-create-home \
        --no-log-init \
        --uid 1000 \
        --gid 1000 \
        --home-dir /app/data \
        --shell /usr/sbin/nologin \
        melodarr \
    && mkdir -p /app/data \
    && chown 1000:1000 /app/data
COPY backend ./backend
COPY frontend/icons ./frontend/icons
# The image regression suite checks the packaged deployment configuration.
COPY tests ./tests
COPY .dockerignore Dockerfile docker-compose.yml README.md LICENSE ./
COPY --from=frontend-build /app/frontend/static /app/frontend/static
ENV HOME=/app/data \
    MELODARR_VERSION=${MELODARR_VERSION} \
    MELODARR_DATABASE=/app/data/melodarr.db \
    MELODARR_CACHE_DATABASE=/app/data/cache/metadata.db
EXPOSE 5056
USER melodarr:melodarr
CMD ["gunicorn", "--chdir=/app", "--config=/app/backend/gunicorn.conf.py", "backend.app:app"]
