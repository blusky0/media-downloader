"""Happy Capy 分类列表 LRU 持久化缓存（每组件可配置最多缓存分类数）。"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from .config import CONFIG_DIR

CACHE_FILE = CONFIG_DIR / "browse_cache.json"
CACHE_CFG_FILE = CONFIG_DIR / "browse_cache_cfg.json"
_LOCK = threading.Lock()
_LOADED = False
# 结构: { provider_id: { "category_id::page": {"ts": float, "last_access": float, "data": dict} } }
_STORE: dict[str, dict[str, dict[str, Any]]] = {}
_CFG: dict[str, Any] = {"max_cats_per_provider": 10, "ttl_seconds": 1800}


def _load_locked() -> None:
    global _LOADED, _STORE, _CFG
    if _LOADED:
        return
    _LOADED = True
    if CACHE_CFG_FILE.exists():
        try:
            raw_cfg = json.loads(CACHE_CFG_FILE.read_text(encoding="utf-8"))
            if isinstance(raw_cfg, dict):
                _CFG["max_cats_per_provider"] = max(1, min(int(raw_cfg.get("max_cats_per_provider") or 10), 50))
                _CFG["ttl_seconds"] = max(60, min(int(raw_cfg.get("ttl_seconds") or 1800), 86400))
        except Exception:
            pass
    if CACHE_FILE.exists():
        try:
            raw = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                _STORE = raw
        except Exception:
            _STORE = {}


def _save_store_locked() -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(_STORE, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(CACHE_FILE)
    except Exception:
        pass


def get_cache_config() -> dict[str, Any]:
    with _LOCK:
        _load_locked()
        total_entries = sum(len(v) for v in _STORE.values())
        size_kb = round(CACHE_FILE.stat().st_size / 1024, 1) if CACHE_FILE.exists() else 0.0
        return {
            "max_cats_per_provider": int(_CFG["max_cats_per_provider"]),
            "ttl_seconds": int(_CFG["ttl_seconds"]),
            "cached_providers": len(_STORE),
            "cached_entries": total_entries,
            "disk_size_kb": size_kb,
        }


def set_cache_config(max_cats_per_provider: int | None = None, ttl_seconds: int | None = None) -> dict[str, Any]:
    with _LOCK:
        _load_locked()
        if max_cats_per_provider is not None:
            _CFG["max_cats_per_provider"] = max(1, min(int(max_cats_per_provider), 50))
        if ttl_seconds is not None:
            _CFG["ttl_seconds"] = max(60, min(int(ttl_seconds), 86400))
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            CACHE_CFG_FILE.write_text(json.dumps(_CFG, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        # 立即按新上限裁剪 LRU 条目
        limit = int(_CFG["max_cats_per_provider"])
        trimmed = False
        for pid, bucket in list(_STORE.items()):
            if len(bucket) > limit:
                ordered = sorted(bucket.items(), key=lambda kv: float(kv[1].get("last_access") or 0), reverse=True)
                _STORE[pid] = dict(ordered[:limit])
                trimmed = True
        if trimmed:
            _save_store_locked()
    return get_cache_config()


def get_cached_browse(provider_id: str, category_id: str, page: int, allow_stale: bool = False) -> dict[str, Any] | None:
    """读取缓存的分类列表；命中时更新 LRU 访问时间。"""
    key = f"{category_id}::{page}"
    now = time.time()
    with _LOCK:
        _load_locked()
        bucket = _STORE.get(provider_id)
        if not bucket or key not in bucket:
            return None
        entry = bucket[key]
        age = now - float(entry.get("ts") or 0)
        if not allow_stale and age > float(_CFG["ttl_seconds"]):
            return None
        entry["last_access"] = now
        src = entry.get("data") or {}
        return {
            **src,
            "items": [dict(it) for it in (src.get("items") or [])],
            "cached": True,
            "cache_age_sec": int(age),
        }


def set_cached_browse(provider_id: str, category_id: str, page: int, data: dict[str, Any]) -> None:
    """写入分类列表缓存，超出每组件上限时按 LRU 自动淘汰最久未用的分类。"""
    items = data.get("items") or []
    if not items:
        return
    key = f"{category_id}::{page}"
    now = time.time()
    with _LOCK:
        _load_locked()
        bucket = _STORE.setdefault(provider_id, {})
        bucket[key] = {
            "ts": now,
            "last_access": now,
            "data": {**data, "items": [dict(it) for it in items]},
        }
        limit = int(_CFG["max_cats_per_provider"])
        if len(bucket) > limit:
            ordered = sorted(bucket.items(), key=lambda kv: float(kv[1].get("last_access") or 0), reverse=True)
            _STORE[provider_id] = dict(ordered[:limit])
        _save_store_locked()


def clear_browse_cache(provider_id: str = "") -> dict[str, Any]:
    with _LOCK:
        _load_locked()
        if provider_id:
            _STORE.pop(provider_id, None)
        else:
            _STORE.clear()
        _save_store_locked()
    return get_cache_config()
