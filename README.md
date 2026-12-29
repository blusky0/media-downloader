# Media Downloader

插件化多引擎 NAS 媒体下载、在线观看与有声书归档中心（FastAPI + 响应式前端，PC / 手机自适应）。

当前版本：**`v2.15`**

## 主要功能

- **多引擎下载**：统一管理 8 大下载引擎（`happy_capy`、B站 / YouTube、有声书 / 播客、Telegram、微博、X / Gallery-DL、抖音 / TikTok、通用下载）。
- **Happy Capy 聚合与在线观看**：组件订阅与分类浏览、跨组件搜索、在线选集与多季连播、外部播放器唤起、多季打包与备份导出。
- **B站 / YouTube 追更与搜索**：关键词搜索视频 / 频道，支持字幕下载、去重与定时追更。
- **有声书 / 播客**：多源搜索订阅，支持本地文件 / 文件夹（TXT、EPUB、PDF 等）转有声书、多节点 TTS 与自动回退。
- **Telegram / 微博 / X / 抖音**：频道/消息搜索归档、图文视频下载、定时增量追更与防风控队列。
- **文件浏览与播放**：支持视频、音频、PDF、TXT 等多格式浏览、在线预览与外部播放器唤起。
- **统一配置与同步**：集中管理代理、CookieCloud 自动同步、磁盘剩余空间红线、Emby `.nfo` 刮削及跨端偏好/进度同步。
- **智能投递**：提供 `POST /api/ingest` 接口，支持快捷指令一键分流下载。

## 快速开始

支持 `linux/amd64` 与 `linux/arm64`，镜像地址：**`ghcr.io/blusky0/media-downloader:latest`**。

将以下内容保存为 `docker-compose.yml`（按需修改挂载目录与可选环境变量）：

```yaml
services:
  media-downloader:
    image: ghcr.io/blusky0/media-downloader:latest
    container_name: media-downloader
    restart: always
    ports:
      - "8791:8791"
    environment:
      - TZ=Asia/Shanghai
      - CONFIG_ROOT=/config
      - DOWNLOAD_ROOT=/downloads
      - AUDIOBOOK_ROOT=/audiobooks
      # 可选：局域网代理（无需代理留空即可）
      - DEFAULT_PROXY_URL=
      - DEFAULT_SOCKS5_PROXY=
      # 可选：外部服务默认地址（均可在网页设置中修改）
      - DEFAULT_WIDGETS_URL=
      - DEFAULT_COOKIECLOUD_URL=
      - DEFAULT_COOKIECLOUD_UUID=
      - TIKTOK_DOWNLOADER_URL=http://tiktok-downloader:5555
    volumes:
      - ./config/media_downloader:/config/media_downloader
      - ./config/happy_capy:/config/happy_capy
      - ./config/gallery_dl:/config/gallery_dl
      - ./downloads:/downloads
      - ./audiobooks:/audiobooks
    depends_on:
      - tiktok-downloader

  # 可选：抖音 / TikTok 伴生解析服务（不需要时可连同上方 depends_on 一并删除）
  tiktok-downloader:
    image: joeanamier/tiktok-downloader:latest
    container_name: tiktok-downloader
    restart: always
    ports:
      - "5555:5555"
    environment:
      - TZ=Asia/Shanghai
    volumes:
      - ./config/tiktok_downloader:/app/Volume
```

启动服务：

```bash
docker compose up -d
```

启动后访问：**`http://<你的NAS或服务器IP>:8791`**，在「设置」页按需配置代理、CookieCloud、磁盘红线与下载目录。

## 添加 Happy Capy 详细步骤

`Media Downloader` 本身不包含视频源，需对接已部署的 **Happy Capy** 后端服务（默认端口 `8789`）：

1. **确认后端地址**：先确认 Happy Capy 服务已运行，且浏览器可正常访问订阅清单地址：
   `http://<你的HappyCapy服务IP>:8789/widgets.json`
2. **页面内一键添加（推荐）**：
   - 打开 `Media Downloader` 网页端，切换到 **Happy Capy** 页面；
   - 在顶部订阅地址输入框中填入 `http://<你的HappyCapy服务IP>:8789/widgets.json`；
   - 点击右侧 **「同步」** 按钮，自动拉取全部组件与分类列表。
3. **环境变量预设（可选）**：也可在 `docker-compose.yml` 中直接填写以下变量，启动时自动作为默认地址：
   ```yaml
   - DEFAULT_WIDGETS_URL=http://<你的HappyCapy服务IP>:8789/widgets.json
   ```
4. **同步后建议操作**：
   - 点击 **「刷新缓存」** 或 **「检测状态」** 预加载各组件分类并刷新可用状态；
   - 需要走代理的组件可在对应设置中启用局域网代理；
   - 如需 Emby 刮削，可在「设置」页开启 `.nfo` 与封面生成；
   - 支持跨组件同名检测：下载时如检测到其他组件已下载同名剧集，会自动弹出时长 / 分辨率 / 画面相似度对比窗。

## PC 核显硬编辅助与远程唤醒（WOL，可选）

当短剧合并遇到少数异类分辨率（如 `1922x1080`、`1280x720`）时，可把这些“少数派”文件交给局域网内开着的 PC 用核显硬编统一规格（比 NAS CPU 软编快 10 倍以上）；PC 离线或关机时自动无感降级为原有分段无损合并。

1. **PC 端准备**：
   - 无需安装额外 pip 包，只需 **Python 3.10+** 与 **FFmpeg / FFprobe**（支持 `hevc_qsv` / `libx265`）。
   - 启动 `tools/pc_qsv_worker/启动_PC硬编节点.pyw`（详见 [tools/pc_qsv_worker/README.md](tools/pc_qsv_worker/README.md)），可放入 Windows 开机自启目录（`shell:startup`）实现无黑框后台常驻；探活地址：`http://<你的PC局域网IP>:8795/health`。
2. **NAS 容器端配置（二选一）**：
   - **环境变量**（写在 `docker-compose.yml`）：
     ```yaml
     - PC_TRANSCODE_URL=http://<你的PC局域网IP>:8795
     - PC_TRANSCODE_TOKEN=          # 可选，与 PC_WORKER_TOKEN 一致
     - PC_WOL_MAC=AA-BB-CC-DD-EE-FF # 可选，PC 有线网卡 MAC 地址（用于网页远程唤醒）
     - PC_WOL_BROADCAST=192.168.x.255 # 可选，局域网广播地址
     ```
   - **配置文件**（`config/settings.json`）：对应键名为 `hc_pc_transcode_url`、`hc_pc_transcode_token`、`hc_pc_wol_mac`、`hc_pc_wol_broadcast`。
3. **网页端状态灯与唤醒**：
   - 配置后，Happy Capy 顶部「快照」按钮旁会显示状态按钮：**`PC硬编 ●在线`**（绿）/ **`●忙`**（黄）/ **`○唤醒`**（灰）。
   - 当 PC 关机显示 **`PC硬编 ○唤醒`** 时，点击即可由 NAS 发送 **WOL 魔术包**（UDP 9 / 7）远程开机（需主板 BIOS 与有线网卡开启 Wake-on-LAN）。

## 配套工具（`tools/`）

- `tools/pc_qsv_worker/`：PC 端轻量核显硬编节点（`pc_qsv_worker.py` / `启动_PC硬编节点.pyw` / `README.md`）。
- `tools/启动_PC语音合成节点.pyw`：PC 端局域网语音合成节点。
- `tools/注册_外部播放器协议.py`：Windows 外部播放器（PotPlayer / VLC）协议注册与续播桥接。

## 本地构建

```bash
docker build -t media-downloader:latest .
```
