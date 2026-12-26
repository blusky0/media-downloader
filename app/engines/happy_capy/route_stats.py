"""组件多线路连接测速与持久化择优模块。"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from typing import Any

from .config import CONFIG_DIR

STATS_FILE = CONFIG_DIR / "route_stats.json"
_LOCK = threading.Lock()
_CACHE: dict[str, dict[str, dict[str, Any]]] | None = None


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _load_locked() -> dict[str, dict[str, dict[str, Any]]]:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    if STATS_FILE.exists():
        try:
            raw = json.loads(STATS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                _CACHE = raw
                return _CACHE
        except Exception:
            pass
    _CACHE = {}
    return _CACHE


def _save_locked(data: dict[str, dict[str, dict[str, Any]]]) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATS_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATS_FILE)
    except Exception:
        pass


def record_route_result(
    provider_id: str,
    origin: str,
    ok: bool,
    elapsed_ms: int,
) -> None:
    """记录某组件一条线路的实测延迟与成败状态并持久化落盘。"""
    pid = str(provider_id or "").strip()
    url = str(origin or "").rstrip("/")
    if not pid or not url:
        return
    ms = max(1, int(elapsed_ms))
    now_s = _now_str()
    now_ts = int(time.time())
    with _LOCK:
        data = _load_locked()
        bucket = data.setdefault(pid, {})
        rec = bucket.setdefault(
            url,
            {
                "origin": url,
                "avg_ms": 0,
                "last_ms": 0,
                "ok_count": 0,
                "fail_count": 0,
                "consecutive_fail": 0,
                "last_ok_at": "",
                "last_fail_at": "",
                "updated_at": 0,
            },
        )
        if ok:
            prev_avg = int(rec.get("avg_ms") or 0)
            rec["avg_ms"] = ms if prev_avg <= 0 else int(round(prev_avg * 0.6 + ms * 0.4))
            rec["last_ms"] = ms
            rec["ok_count"] = int(rec.get("ok_count") or 0) + 1
            rec["consecutive_fail"] = 0
            rec["last_ok_at"] = now_s
        else:
            rec["fail_count"] = int(rec.get("fail_count") or 0) + 1
            rec["consecutive_fail"] = int(rec.get("consecutive_fail") or 0) + 1
            rec["last_fail_at"] = now_s
        rec["updated_at"] = now_ts
        _save_locked(data)


def rank_routes(provider_id: str, routes: list[str]) -> list[str]:
    """按历史实测速度（平均延迟 + 连续失败惩罚）从快到慢排序候选线路。"""
    clean: list[str] = []
    seen: set[str] = set()
    for r in routes:
        u = str(r or "").rstrip("/")
        if u and u not in seen:
            seen.add(u)
            clean.append(u)
    if not clean:
        return []

    with _LOCK:
        bucket = dict(_load_locked().get(str(provider_id or "").strip(), {}))

    def _score(origin: str) -> tuple[int, float, int]:
        rec = bucket.get(origin)
        is_slow_main = 1 if "huangguoai.com" in origin.lower() else 0
        if not rec:
            # 未测过的镜像优先于已知慢主站
            return (1 if is_slow_main else 0, 5000.0 if is_slow_main else 2500.0, 0)
        ok_n = int(rec.get("ok_count") or 0)
        fail_n = int(rec.get("fail_count") or 0)
        consec_fail = int(rec.get("consecutive_fail") or 0)
        avg_ms = float(rec.get("avg_ms") or 5000.0)
        # 连续失败 2 次以上显著降权，避免反复踩死节点
        if consec_fail >= 2:
            return (2, avg_ms + consec_fail * 3000.0, fail_n)
        if ok_n == 0 and fail_n > 0:
            return (2, 8000.0 + fail_n * 1000.0, fail_n)
        return (0, avg_ms + consec_fail * 1200.0, -ok_n)

    clean.sort(key=_score)
    return clean


def get_all_route_stats(provider_id: str = "") -> dict[str, Any]:
    """返回已记录的线路速度统计（按速度升序排列）。"""
    with _LOCK:
        data = _load_locked()
        if provider_id:
            bucket = data.get(provider_id, {})
            rows = sorted(bucket.values(), key=lambda x: (int(x.get("consecutive_fail") or 0) >= 2, int(x.get("avg_ms") or 999999)))
            return {"provider_id": provider_id, "routes": rows}
        out: dict[str, list[dict[str, Any]]] = {}
        for pid, bucket in data.items():
            out[pid] = sorted(
                bucket.values(),
                key=lambda x: (int(x.get("consecutive_fail") or 0) >= 2, int(x.get("avg_ms") or 999999)),
            )
        return {"providers": out}
