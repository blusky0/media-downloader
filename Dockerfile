FROM python:3.12-slim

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
      ffmpeg curl ca-certificates tar tzdata unzip && \
    rm -rf /var/lib/apt/lists/*

# 安装 Deno（yt-dlp 官方默认 JS 运行时，按容器真实架构 uname -m 区分 x86_64 / aarch64）
RUN set -eux; \
    m="$(uname -m)"; \
    deno_arch="x86_64-unknown-linux-gnu"; \
    if [ "$m" = "aarch64" ] || [ "$m" = "arm64" ]; then deno_arch="aarch64-unknown-linux-gnu"; fi; \
    url="https://github.com/denoland/deno/releases/latest/download/deno-${deno_arch}.zip"; \
    proxy_opt=""; \
    if [ -n "${PROXY_URL}" ]; then proxy_opt="--proxy ${PROXY_URL}"; fi; \
    if curl -fsSL ${proxy_opt} --retry 3 --max-time 90 "$url" -o /tmp/deno.zip; then \
      unzip -oq /tmp/deno.zip -d /usr/local/bin && chmod +x /usr/local/bin/deno && \
      rm -f /tmp/deno.zip && ls -lh /usr/local/bin/deno; \
    else \
      echo "WARN: deno download failed, yt-dlp will run without JS runtime"; \
    fi

# 安装 N_m3u8DL-RE（支持 x86_64 / aarch64，可选 PROXY_URL）
RUN set -eux; \
    m="$(uname -m)"; \
    arch="x64"; \
    if [ "$m" = "aarch64" ] || [ "$m" = "arm64" ]; then arch="arm64"; fi; \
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
COPY VERSION /app/VERSION

EXPOSE 8791
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8791"]
