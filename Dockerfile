FROM node:22-bookworm-slim AS web

WORKDIR /src/frontend
COPY frontend/package*.json ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build


FROM python:3.12-slim-bookworm AS runtime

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
RUN pip install --no-cache-dir -r backend/requirements.txt

# 上游字数检查与项目校验脚本使用 Node 运行
COPY --from=web /usr/local/bin/node /usr/local/bin/node
COPY backend backend
COPY rules rules
COPY --from=web /src/frontend/dist frontend/dist

RUN mkdir -p /data && chown -R atw:atw /data /app
USER atw

EXPOSE 8000
WORKDIR /app/backend
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
