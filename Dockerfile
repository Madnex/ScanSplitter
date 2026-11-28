FROM node:24-bookworm-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/scansplitter
COPY pyproject.toml README.md LICENSE ./
COPY src/ ./src/
COPY --from=frontend /build/src/scansplitter/static/ ./src/scansplitter/static/
RUN python -m pip install --no-cache-dir .
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["scansplitter", "api"]
ENV PYTHONUNBUFFERED=1
COPY --from=rclone/rclone:latest /usr/local/bin/rclone /usr/local/bin/rclone
ENTRYPOINT ["scansplitter", "api"]
