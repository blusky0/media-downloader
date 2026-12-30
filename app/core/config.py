"""统一媒体下载中心全局配置。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

CONFIG_ROOT = Path(os.getenv("CONFIG_ROOT", "/config"))
DOWNLOAD_ROOT = Path(os.getenv("DOWNLOAD_ROOT", "/downloads"))
MEDIA_BASE_DIR = DOWNLOAD_ROOT / os.getenv("MEDIA_SUBDIR", "MediaDownloader")

MD_CONFIG_DIR = CONFIG_ROOT / "media_downloader"
HC_CONFIG_DIR = CONFIG_ROOT / "happy_capy"
GDL_CONFIG_DIR = CONFIG_ROOT / "gallery_dl"
DY_CONFIG_DIR = MD_CONFIG_DIR / "douyin"
VIDEO_SUBS_CONFIG_DIR = MD_CONFIG_DIR / "video_subs"
PODCAST_CONFIG_DIR = MD_CONFIG_DIR / "podcast"
WEIBO_CONFIG_DIR = MD_CONFIG_DIR / "weibo"
TG_CONFIG_DIR = MD_CONFIG_DIR / "telegram"

HC_DOWNLOAD_DIR = MEDIA_BASE_DIR / os.getenv("HC_SUBDIR", "HappyCapy")
GDL_DOWNLOAD_DIR = MEDIA_BASE_DIR / os.getenv("GDL_SUBDIR", "X")
DY_DOWNLOAD_DIR = MEDIA_BASE_DIR / os.getenv("DY_SUBDIR", "抖音")
BILI_DOWNLOAD_DIR = MEDIA_BASE_DIR / os.getenv("BILI_SUBDIR", "B站")
YT_DOWNLOAD_DIR = MEDIA_BASE_DIR / os.getenv("YT_SUBDIR", "YouTube")
VIDEO_SUBS_DOWNLOAD_DIR = MEDIA_BASE_DIR
WEIBO_DOWNLOAD_DIR = MEDIA_BASE_DIR / os.getenv("WEIBO_SUBDIR", "微博")
TG_DOWNLOAD_DIR = MEDIA_BASE_DIR / os.getenv("TG_SUBDIR", "Telegram")
AUDIOBOOK_ROOT = Path(os.getenv("AUDIOBOOK_ROOT", "/audiobooks"))
PODCAST_FALLBACK_DIR = MEDIA_BASE_DIR / os.getenv("PODCAST_SUBDIR", "有声书")
GENERIC_DOWNLOAD_DIR = MEDIA_BASE_DIR / os.getenv("GENERIC_SUBDIR", "通用")

DEFAULT_WIDGETS_URL = os.getenv("DEFAULT_WIDGETS_URL", "")
DEFAULT_PROXY_URL = os.getenv("DEFAULT_PROXY_URL", "")
DEFAULT_SOCKS5_PROXY = os.getenv("DEFAULT_SOCKS5_PROXY", "")
DEFAULT_COOKIECLOUD_URL = os.getenv("DEFAULT_COOKIECLOUD_URL", "")
DEFAULT_COOKIECLOUD_UUID = os.getenv("DEFAULT_COOKIECLOUD_UUID", "")
TIKTOK_DOWNLOADER_URL = os.getenv("TIKTOK_DOWNLOADER_URL", "http://tiktok-downloader:5555")

GLOBAL_SETTINGS_PATH = MD_CONFIG_DIR / "settings.json"

DEFAULT_GLOBAL_SETTINGS: dict[str, Any] = {
    "proxy_url": DEFAULT_PROXY_URL,
    "hc_widgets_url": DEFAULT_WIDGETS_URL,
    "hc_max_concurrent": 2,
    "hc_segment_threads": 6,
    "hc_search_concurrency": 6,
    "hc_search_timeout_sec": 10,
    "hc_batch_soft_limit": 200,
    "hc_min_free_gb": 100,
    "global_min_free_gb": 100,
    "hc_folder_template": "provider",
    "hc_pc_transcode_enabled": True,
    "hc_pc_transcode_url": os.getenv("PC_TRANSCODE_URL", ""),
    "hc_pc_transcode_token": os.getenv("PC_TRANSCODE_TOKEN", ""),
    "hc_pc_wol_mac": os.getenv("PC_WOL_MAC", ""),
    "hc_pc_wol_broadcast": os.getenv("PC_WOL_BROADCAST", "255.255.255.255"),
    "generic_max_concurrent": 2,
    "generic_default_proxy": True,
    "generic_subdir": "通用",
    "cookiecloud_url": DEFAULT_COOKIECLOUD_URL,
    "cookiecloud_uuid": DEFAULT_COOKIECLOUD_UUID,
    "cookiecloud_password": "",
    "cookiecloud_auto_sync": True,
    "emby_nfo_enabled": False,
    "ingest_token": "",
    "podcast_output_mode": "audiobooks",
    "tg_api_id": "",
    "tg_api_hash": "",
}


def is_disk_below_redline(target_dir: Path | None = None) -> tuple[bool, float, int]:
    """检查目标目录所在磁盘剩余空间是否低于全局红线（默认 100 GB，0 表示不限制）。"""
    import shutil as _shutil

    settings = load_global_settings()
    raw = settings.get("global_min_free_gb")
    if raw is None:
        raw = settings.get("hc_min_free_gb", 100)
    try:
        redline = max(0, int(raw if raw is not None else 100))
    except (TypeError, ValueError):
        redline = 100
    if redline <= 0:
        return False, 0.0, 0
    check_path = target_dir if (target_dir and target_dir.exists()) else DOWNLOAD_ROOT
    if not check_path.exists():
        return False, 0.0, redline
    try:
        free_gb = _shutil.disk_usage(str(check_path)).free / (1024**3)
        return free_gb < redline, round(free_gb, 1), redline
    except OSError:
        return False, 0.0, redline


SECRET_SETTINGS_KEYS = ("cookiecloud_password", "tg_api_hash")


def _mask_settings(data: dict[str, Any]) -> dict[str, Any]:
    masked = dict(data)
    masked["cookiecloud_has_password"] = bool(str(masked.get("cookiecloud_password") or "").strip())
    masked["cookiecloud_password"] = ""
    masked["tg_has_api_hash"] = bool(str(masked.get("tg_api_hash") or "").strip())
    masked["tg_api_hash"] = ""
    return masked


def get_podcast_download_dir() -> Path:
    mode = str(load_global_settings(include_secrets=True).get("podcast_output_mode") or "audiobooks")
    if mode == "audiobooks" and AUDIOBOOK_ROOT.exists() and os.access(AUDIOBOOK_ROOT, os.W_OK):
        return AUDIOBOOK_ROOT
    PODCAST_FALLBACK_DIR.mkdir(parents=True, exist_ok=True)
    return PODCAST_FALLBACK_DIR


def ensure_root_dirs() -> None:
    for d in (
        MD_CONFIG_DIR,
        HC_CONFIG_DIR,
        GDL_CONFIG_DIR,
        DY_CONFIG_DIR,
        VIDEO_SUBS_CONFIG_DIR,
        PODCAST_CONFIG_DIR,
        WEIBO_CONFIG_DIR,
        TG_CONFIG_DIR,
        HC_DOWNLOAD_DIR,
        GDL_DOWNLOAD_DIR,
        DY_DOWNLOAD_DIR,
        BILI_DOWNLOAD_DIR,
        YT_DOWNLOAD_DIR,
        WEIBO_DOWNLOAD_DIR,
        TG_DOWNLOAD_DIR,
        GENERIC_DOWNLOAD_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)


def load_global_settings(include_secrets: bool = False) -> dict[str, Any]:
    ensure_root_dirs()
    data = dict(DEFAULT_GLOBAL_SETTINGS)
    # 兼容迁移旧版 happy-capy-downloader 的 settings.json
    legacy_hc_settings = HC_CONFIG_DIR / "settings.json"
    if not GLOBAL_SETTINGS_PATH.exists() and legacy_hc_settings.exists():
        try:
            old = json.loads(legacy_hc_settings.read_text(encoding="utf-8"))
            mapping = {
                "proxy_url": "proxy_url",
                "widgets_url": "hc_widgets_url",
                "max_concurrent_downloads": "hc_max_concurrent",
                "segment_threads": "hc_segment_threads",
                "search_concurrency": "hc_search_concurrency",
                "search_timeout_sec": "hc_search_timeout_sec",
                "batch_soft_limit": "hc_batch_soft_limit",
                "folder_template": "hc_folder_template",
            }
            for ok, nk in mapping.items():
                if ok in old and old[ok] is not None:
                    data[nk] = old[ok]
        except Exception:
            pass
    if GLOBAL_SETTINGS_PATH.exists():
        try:
            saved = json.loads(GLOBAL_SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if k in DEFAULT_GLOBAL_SETTINGS and v is not None:
                        data[k] = v
        except Exception:
            pass
    return data if include_secrets else _mask_settings(data)


def save_global_settings(updates: dict[str, Any]) -> dict[str, Any]:
    cur = load_global_settings(include_secrets=True)
    if updates.get("cookiecloud_clear_password"):
        cur["cookiecloud_password"] = ""
    if updates.get("tg_clear_api_hash"):
        cur["tg_api_hash"] = ""
    for k, v in updates.items():
        if k in SECRET_SETTINGS_KEYS:
            # 留空提交时保留已保存密钥，避免前端占位保存清空原值
            if v is not None and str(v).strip():
                cur[k] = str(v).strip()
        elif k in DEFAULT_GLOBAL_SETTINGS and v is not None:
            if k in ("global_min_free_gb", "hc_min_free_gb"):
                try:
                    cur[k] = max(0, int(v))
                except (TypeError, ValueError):
                    continue
            else:
                cur[k] = v
    GLOBAL_SETTINGS_PATH.write_text(
        json.dumps(cur, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return _mask_settings(cur)


def extract_backend_token(url: str) -> str:
    """从 Happy Capy 组件/订阅地址中提取鉴权 token（兼容 token / access_token / api_key / key）。"""
    from urllib.parse import parse_qs, urlsplit

    raw = (url or "").strip()
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        raw = "http://" + raw
    qs = parse_qs(urlsplit(raw).query)
    for k in ("token", "access_token", "api_key", "key"):
        vals = qs.get(k)
        if vals and vals[0].strip():
            return vals[0].strip()
    return ""


def derive_backend_base(url: str) -> str:
    """从订阅地址或单组件地址中提取干净的 Happy Capy 后端根地址（自动剥离 query token 与 /widgets/*.js）。"""
    import re
    from urllib.parse import urlsplit, urlunsplit

    raw = (url or "").strip()
    if not raw:
        raw = DEFAULT_WIDGETS_URL
    if not raw.startswith(("http://", "https://")):
        raw = "http://" + raw
    parts = urlsplit(raw)
    path = (parts.path or "").rstrip("/")
    low = path.lower()
    for suffix in ("/widgets.json", "/widgets.rex", "/api/v1/providers", "/api/v1"):
        if low.endswith(suffix):
            path = path[: -len(suffix)]
            break
    else:
        # 兼容单组件地址，如 /widgets/hongguo.js?token=...
        m = re.match(r"^(.*?)/widgets/[^/]+\.(?:js|mjs)$", path, flags=re.IGNORECASE)
        if m:
            path = m.group(1)
    return urlunsplit((parts.scheme, parts.netloc, path.rstrip("/"), "", "")).rstrip("/")
