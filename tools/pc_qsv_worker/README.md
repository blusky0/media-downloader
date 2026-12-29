# PC 核显硬编节点（pc_qsv_worker）

配合 `media-downloader` NAS 容器使用：合并短剧时遇到少数异类分辨率/编码（如 `1922x1080`、`1280x720`），若本机节点在线则自动通过 Intel QSV（`hevc_qsv`，无核显时自动回退 `libx265`）低优先级统一规格；PC 关机或离线时 NAS 自动无感降级为原有分段无损合并。

## 1. PC 环境要求
- **Python 3.10+**（零第三方 pip 依赖）
- **FFmpeg + FFprobe**（加入系统 `PATH`，或通过 `FFMPEG_BIN` / `FFPROBE_BIN` 指定）

## 2. 启动与开机自启
- **后台静默启动**：双击 `启动_PC硬编节点.pyw`
- **命令行查看日志**：`python pc_qsv_worker.py`
- **Windows 开机自启**：按 `Win + R` 输入 `shell:startup`，创建快捷方式指向 `pythonw.exe`，参数填写本目录 `pc_qsv_worker.py` 的完整路径即可。
- **探活验证**：浏览器访问 `http://<你的PC局域网IP>:8795/health`，返回 `{"ok": true, ...}` 即表示就绪。

## 3. 可选环境变量
| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `PC_WORKER_HOST` | `0.0.0.0` | 监听地址 |
| `PC_WORKER_PORT` | `8795` | 监听端口 |
| `PC_WORKER_TOKEN` | 空（免密） | 简单鉴权口令（需与 NAS 端 `PC_TRANSCODE_TOKEN` 一致） |
| `FFMPEG_BIN` / `FFPROBE_BIN` | 自动从 `PATH` 查找 | 手动指定可执行文件路径 |
| `PC_WORKER_TMP` | 脚本同级 `tmp/` | 转码临时目录（完成后自动清理） |
