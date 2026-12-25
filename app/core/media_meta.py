"""各引擎共享的文件名清洗、JSON 状态读写与 Emby 刮削 (.nfo) 辅助工具。"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from app.core.config import load_global_settings

_INVALID_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def sanitize_name(name: str, max_len: int = 90, fallback: str = "") -> str:
    s = _INVALID_RE.sub(" ", (name or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .")
    if s:
        return s[:max_len].rstrip(" .")
    return fallback or f"media_{int(time.time())}"


def load_json_state(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    data = {k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v) for k, v in default.items()}
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                data.update(saved)
        except Exception:
            pass
    return data


def save_json_state(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def append_engine_log(log_file: Path, lock: Any, level: str, msg: str, max_lines: int = 1200) -> None:
    line = f"{now_str()} [{level}] {msg}"
    with lock:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        try:
            lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            if len(lines) > max_lines:
                log_file.write_text("\n".join(lines[-800:]) + "\n", encoding="utf-8")
        except Exception:
            pass


def format_aired_date(raw: str = "") -> str:
    digits = re.sub(r"\D+", "", raw or "")
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return datetime.now().strftime("%Y-%m-%d")


def write_video_nfo(
    media_path: Path,
    title: str,
    creator: str = "",
    plot: str = "",
    aired: str = "",
    platform: str = "",
    source_url: str = "",
    force: bool = False,
) -> Path | None:
    """按开关为已下载视频生成 Emby 兼容的单集/单部 .nfo 元数据文件。"""
    if not force and not load_global_settings(include_secrets=True).get("emby_nfo_enabled"):
        return None
    if not media_path.exists():
        return None
    nfo_path = media_path.with_suffix(".nfo")
    aired_str = format_aired_date(aired)
    year_str = aired_str[:4]
    safe_title = xml_escape((title or media_path.stem).strip())
    safe_creator = xml_escape((creator or "未知作者").strip())
    safe_plot = xml_escape((plot or source_url or safe_title).strip())
    safe_studio = xml_escape((platform or "MediaDownloader").strip())
    xml = (
        '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n'
        "<movie>\n"
        f"  <title>{safe_title}</title>\n"
        f"  <originaltitle>{safe_title}</originaltitle>\n"
        f"  <year>{year_str}</year>\n"
        f"  <premiered>{aired_str}</premiered>\n"
        f"  <studio>{safe_studio}</studio>\n"
        f"  <director>{safe_creator}</director>\n"
        f"  <genre>{safe_studio}</genre>\n"
        f"  <plot>{safe_plot}</plot>\n"
        "</movie>\n"
    )
    nfo_path.write_text(xml, encoding="utf-8")

    # 同步为作者目录补充合集 tvshow.nfo（若不存在）
    if creator:
        parent_nfo = media_path.parent / "tvshow.nfo"
        if not parent_nfo.exists():
            parent_xml = (
                '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n'
                "<tvshow>\n"
                f"  <title>{safe_creator}</title>\n"
                f"  <studio>{safe_studio}</studio>\n"
                f"  <plot>{safe_studio} 博主合集：{safe_creator}</plot>\n"
                "</tvshow>\n"
            )
            parent_nfo.write_text(parent_xml, encoding="utf-8")
    return nfo_path


def get_dir_storage_stats(root_dir: Path) -> dict[str, Any]:
    count = 0
    total_bytes = 0
    try:
        if root_dir.exists():
            for p in root_dir.rglob("*"):
                if p.is_file() and not p.name.endswith((".part", ".ytdl", ".temp")):
                    count += 1
                    total_bytes += p.stat().st_size
    except Exception:
        pass
    gb = total_bytes / (1024**3)
    return {
        "file_count": count,
        "total_bytes": total_bytes,
        "size_text": f"{gb:.2f} GB" if gb >= 1 else f"{total_bytes / (1024**2):.1f} MB",
    }
