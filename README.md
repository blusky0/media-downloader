# Media Downloader 统一媒体下载中心

插件化多引擎 NAS 统一媒体下载与归档中心（FastAPI + 原生响应式前端），统一整合代理设置、CookieCloud 全平台自动同步、定时增量追更、Emby `.nfo` 刮削及 iOS 快捷指令一键投递入口。

---

## 核心引擎清单（8 大引擎）

1. **B站 / YouTube 专线追更（`video_subs`）**：基于 `yt-dlp` + `ffmpeg`，自动识别 `b23.tv` / UP 主主页 / YouTube `@频道` / 播放列表；支持自动代理策略（YT 默认走代理 / B站直连）、中英 `.srt` 字幕、画质限制、`--download-archive` 永久去重与 22~27h 随机定时追更。
2. **有声书 / 播客引擎（`podcast`）**：支持小宇宙播客单集与主页、通用 Podcast RSS (`.xml`) 及 B站/YouTube 长视频抽音轨转 `.m4a/.mp3`（附带封面与简介），直通挂载写入 `/audiobooks`（联动 Audiobookshelf 书库）。
3. **微博引擎（`weibo`）**：基于 `gallery-dl` + `yt-dlp` + 直链解析；支持博主主页（`/u/`、`/n/`、`?tabtype=album`）、单条帖子、`weibo.com/tv/show/1034:...` 视频号及 `sinaimg.cn` 图片直链；支持「图文全下 / 仅图片 / 仅视频」筛选。
4. **Telegram 归档引擎（`telegram`）**：集成 `Telethon` 客户端，支持网页端手机号验证码与两步验证登录、已加入频道/群组下拉选择、媒体类型筛选、单线程限速防风控及按消息 ID 断点增量续抓。
5. **X / Gallery-DL 引擎（`gallery_dl`）**：严格单线程串行防风控队列、X 列表/关注列表自动展开、22~27h 随机定时追更、首次全量与增量 `-A 10` 中止、兼容 `/gallery-dl/q` 表单提交。
6. **抖音 / TikTok 引擎（`douyin`）**：联动伴生容器 `tiktok-downloader:5555`，支持整段分享口令自动提取、单条无水印免 Cookie 兜底、博主主页全量及增量追更与按 `aweme_id` 去重。
7. **通用下载 & 智能投递（`generic` + `/api/ingest`）**：粘贴任意 URL 自动识别 `.m3u8`（`N_m3u8DL-RE`）/ 直链 MP4 / `yt-dlp`；提供 `POST /api/ingest` 供 iOS 快捷指令一键将多平台分享文案自动分流投递。
8. **Happy Capy 引擎（`happy_capy`）**：支持自定义 `widgets.json` 组件订阅展开、分类浏览、跨组件并发搜索与下载去重。

---

## 快速开始（Docker Compose）

支持 `linux/amd64`（x86_64 群晖/PC）与 `linux/arm64`（ARM NAS/树莓派/Mac）双架构，镜像托管于 GitHub Container Registry：**`ghcr.io/blusky0/media-downloader:latest`**。

### 1. 准备目录并启动
```bash
mkdir -p media-downloader && cd media-downloader
# 下载本仓库 docker-compose.yml（或按需修改挂载路径）
docker compose up -d
```
启动后浏览器访问：**`http://<你的NAS或服务器IP>:8791`**。

### 2. 初始配置指引
- **设置页**：按需填写局域网代理地址、CookieCloud 地址/UUID/端对端密码（自动同步抖音、X、B站、YouTube、微博 Cookie）、Emby `.nfo` 开关及 Telegram `API ID` / `API Hash`。
- **目录结构**：所有下载文件统一归集在挂载 `/downloads/MediaDownloader/` 下（`B站/`、`YouTube/`、`抖音/`、`微博/`、`X/`、`Telegram/`、`HappyCapy/`、`通用/`）；有声书直出 `/audiobooks/`。

---

## 本地构建（可选）

海外/直连网络：
```bash
docker build -t media-downloader:latest .
```

国内网络加速构建示例：
```bash
docker build \
  --build-arg APT_MIRROR=mirrors.tuna.tsinghua.edu.cn \
  --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
  --build-arg PROXY_URL=http://127.0.0.1:7890 \
  -t media-downloader:latest .
```

## 扩展新引擎
在 `app/engines/<新引擎名>/` 实现 `EngineDescriptor`，并在 `app/main.py` 调用 `register_engine(...)` 即可自动挂载路由、统一队列与健康汇总。
