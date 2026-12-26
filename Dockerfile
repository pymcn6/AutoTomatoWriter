# Base images are pinned to multi-arch OCI index digests (linux/amd64 + linux/arm64)
# resolved from Docker Hub on 2026-12-26. Refresh deliberately and re-test.
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS web

ARG PNPM_VERSION=11.28.5
WORKDIR /src/frontend

# npm is only used to install the pinned pnpm; the app itself is built with pnpm and
# the committed lockfile. Keep PNPM_VERSION in sync with package.json#packageManager.
RUN npm install --global --no-audit --no-fund "pnpm@${PNPM_VERSION}" \
    && pnpm --version

COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build


FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ATW_DATA_DIR=/data \
    ATW_FRONTEND_DIST=/app/frontend/dist

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system atw \
    && useradd --system --gid atw --home-dir /app --shell /usr/sbin/nologin atw

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
# requirements.txt is a complete hash-pinned lock (runtime + transitive dependencies).
RUN pip install --no-cache-dir --require-hashes --no-deps -r backend/requirements.txt

# 上游字数检查与项目校验脚本使用 Node 运行
COPY --from=web /usr/local/bin/node /usr/local/bin/node
COPY backend backend
COPY rules rules
COPY --from=web /src/frontend/dist frontend/dist

RUN mkdir -p /data && chown -R atw:atw /data /app
USER atw

EXPOSE 8000
WORKDIR /app/backend
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=5 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
