# syntax=docker/dockerfile:1
# Base images pinned by digest (scripts/pin_images.py); Dependabot moves tag and digest together.

# Dashboard frontend (frontend/, D-006). Node exists only in these stages: the final image
# gets the built static files, inside the Python package, and no Node at all.
FROM node:24-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS frontend-deps
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json frontend/.npmrc ./
# Exact versions from the lockfile; .npmrc turns off dependency install scripts.
RUN npm ci
COPY frontend ./
# The logos are imported from the one copy in docs/brand.
COPY docs/brand /build/docs/brand

# Lint, typecheck and tests (CI `frontend` job: docker build --target frontend-check).
# Not part of the default build: BuildKit skips stages the final image doesn't use.
FROM frontend-deps AS frontend-check
RUN npm run lint && npm run typecheck && npm test

FROM frontend-deps AS frontend
# Writes /build/src/pulsewatch/web (vite.config.ts: outDir ../src/pulsewatch/web).
RUN npm run build

FROM python:3.13-slim@sha256:d98cc29d3266e535dd9da1099688d9cb3ca4753813571e071763d17725460962 AS build
WORKDIR /src
# Every dependency, and the hatchling build backend, comes from a hash-locked file:
# a package that isn't listed, or whose hash doesn't match, fails the build.
COPY requirements.txt requirements-build.txt ./
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements-build.txt \
 && pip install --no-cache-dir --require-hashes --only-binary=:all: --prefix=/install -r requirements.txt
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY --from=frontend /build/src/pulsewatch/web ./src/pulsewatch/web
# --no-deps: nothing new is resolved here; --no-build-isolation: built with the locked hatchling.
RUN pip install --no-cache-dir --no-deps --no-build-isolation --prefix=/install .

FROM python:3.13-slim@sha256:d98cc29d3266e535dd9da1099688d9cb3ca4753813571e071763d17725460962
RUN useradd --create-home --uid 10001 pulsewatch && mkdir /data && chown pulsewatch /data
COPY --from=build /install /usr/local
USER pulsewatch
WORKDIR /home/pulsewatch
ENV PULSEWATCH_DB_PATH=/data/pulsewatch.db \
    PULSEWATCH_TARGETS_FILE=/config/targets.yaml \
    PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)" || exit 1
ENTRYPOINT ["pulsewatch"]
