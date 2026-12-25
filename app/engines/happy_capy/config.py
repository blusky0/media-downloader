"""桥接全局配置至 Happy Capy 引擎，实现零侵入复用。"""
from __future__ import annotations

from typing import Any

from app.core.config import (
    DEFAULT_PROXY_URL,
    DEFAULT_WIDGETS_URL,
    HC_CONFIG_DIR,
    HC_DOWNLOAD_DIR,
    derive_backend_base,
    load_global_settings,
    save_global_settings,
)

CONFIG_DIR = HC_CONFIG_DIR
DOWNLOAD_DIR = HC_DOWNLOAD_DIR
DB_PATH = CONFIG_DIR / "happy_capy_downloader.db"

_TO_GLOBAL = {
    "widgets_url": "hc_widgets_url",
    "proxy_url": "proxy_url",
    "max_concurrent_downloads": "hc_max_concurrent",
    "segment_threads": "hc_segment_threads",
    "search_concurrency": "hc_search_concurrency",
    "search_timeout_sec": "hc_search_timeout_sec",
    "batch_soft_limit": "hc_batch_soft_limit",
    "folder_template": "hc_folder_template",
}


def ensure_dirs() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)


def load_settings() -> dict[str, Any]:
    g = load_global_settings()
    return {lk: g[gk] for lk, gk in _TO_GLOBAL.items()}


def save_settings(updates: dict[str, Any]) -> dict[str, Any]:
    mapped = {_TO_GLOBAL[k]: v for k, v in updates.items() if k in _TO_GLOBAL and v is not None}
    save_global_settings(mapped)
    return load_settings()


__all__ = [
    "CONFIG_DIR",
    "DOWNLOAD_DIR",
    "DB_PATH",
    "DEFAULT_PROXY_URL",
    "DEFAULT_WIDGETS_URL",
    "derive_backend_base",
    "ensure_dirs",
    "load_settings",
    "save_settings",
]
