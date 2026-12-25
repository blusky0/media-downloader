FROM python:3.12-slim

ARG TARGETARCH=amd64
ARG PROXY_URL=""
ARG APT_MIRROR=""
ARG PIP_INDEX_URL=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 \
    CONFIG_ROOT=/config \
    DOWNLOAD_ROOT=/downloads \
    AUDIOBOOK_ROOT=/audiobooks \
    DEFAULT_WIDGETS_URL="" \
    DEFAULT_PROXY_URL="" \
    TZ=Asia/Shanghai

# 安装 ffmpeg 等基础工具（可选 APT_MIRROR 切换国内镜像）
RUN set -eux; \
    if [ -n "${APT_MIRROR}" ]; then \
      [ -f /etc/apt/sources.list.d/debian.sources ] && sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources || true; \
      [ -f /etc/apt/sources.list ] && sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list || true; \
    fi; \
    apt-get -o Acquire::http::Timeout=30 update && \
    apt-get -o Acquire::http::Timeout=30 install -y --no-install-recommends \
      ffmpeg curl ca-certificates tar tzdata && \
    rm -rf /var/lib/apt/lists/*

# 安装 N_m3u8DL-RE（支持 amd64 / arm64，可选 PROXY_URL）
RUN set -eux; \
    arch="x64"; \
    if [ "${TARGETARCH}" = "arm64" ]; then arch="arm64"; fi; \
    url="https://github.com/nilaoda/N_m3u8DL-RE/releases/download/v0.3.0-beta/N_m3u8DL-RE_v0.3.0-beta_linux-${arch}_20241203.tar.gz"; \
    proxy_opt=""; \
    if [ -n "${PROXY_URL}" ]; then proxy_opt="--proxy ${PROXY_URL}"; fi; \
    if curl -fsSL ${proxy_opt} --retry 3 --max-time 90 "$url" -o /tmp/re.tar.gz; then \
      mkdir -p /tmp/re && tar -xzf /tmp/re.tar.gz -C /tmp/re && \
      find /tmp/re -type f -name "N_m3u8DL-RE" -exec install -m 0755 {} /usr/local/bin/N_m3u8DL-RE \; ; \
      rm -rf /tmp/re /tmp/re.tar.gz; \
    else \
      echo "WARN: N_m3u8DL-RE download failed, fallback to ffmpeg"; \
    fi

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN set -eux; \
    if [ -n "${PIP_INDEX_URL}" ]; then \
      pip install --no-cache-dir -i "${PIP_INDEX_URL}" -r /app/requirements.txt; \
    else \
      pip install --no-cache-dir -r /app/requirements.txt; \
    fi

COPY app /app/app

EXPOSE 8791
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8791"]
