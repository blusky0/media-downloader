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


_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flv", ".ts", ".mp3", ".m4a"}
_SIDECAR_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".nfo", ".srt", ".ass", ".vtt")
_COUNTER_SUFFIX_RE = re.compile(r"\s+\(\d+\)$")


def format_date_ymd(raw: str = "") -> str:
    """将日期字符串格式化为 YYYY-MM-DD。"""
    digits = re.sub(r"\D+", "", raw or "")
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return datetime.now().strftime("%Y-%m-%d")


def strip_counter_suffix(stem: str) -> str:
    return _COUNTER_SUFFIX_RE.sub("", (stem or "").strip()).strip()


def unique_dest_path(dir_path: Path, stem: str, ext: str, *, fallback_date: str = "") -> Path:
    """在 dir_path 下生成无多余数字 ID 的唯一路径；重名则依次使用 ` (2)`, ` (3)`。"""
    dir_path.mkdir(parents=True, exist_ok=True)
    clean_stem = sanitize_name(stem, max_len=95, fallback=fallback_date or format_date_ymd())
    ext_norm = ext if (not ext or ext.startswith(".")) else f".{ext}"
    cand = dir_path / f"{clean_stem}{ext_norm}"
    if not cand.exists() and not (dir_path / clean_stem).exists():
        return cand
    idx = 2
    while True:
        cand = dir_path / f"{clean_stem} ({idx}){ext_norm}"
        if not cand.exists():
            return cand
        idx += 1


def unique_dir_path(dir_path: Path, name: str, *, fallback_date: str = "") -> Path:
    """在 dir_path 下生成唯一子目录路径；重名则依次使用 ` (2)`, ` (3)`。"""
    dir_path.mkdir(parents=True, exist_ok=True)
    clean_name = sanitize_name(name, max_len=95, fallback=fallback_date or format_date_ymd())
    cand = dir_path / clean_name
    if not cand.exists():
        return cand
    idx = 2
    while True:
        cand = dir_path / f"{clean_name} ({idx})"
        if not cand.exists():
            return cand
        idx += 1


def move_with_sidecars(src: Path, dst: Path) -> Path:
    """移动主媒体文件并同步移动同名封面/字幕/.nfo 边车文件。"""
    if not src.exists() or src.resolve() == dst.resolve():
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_stem = src.stem
    src_dir = src.parent
    src.replace(dst)
    for sext in _SIDECAR_EXTS:
        if sext == src.suffix.lower():
            continue
        sc = src_dir / f"{src_stem}{sext}"
        if sc.exists() and sc.is_file():
            target_sc = dst.with_suffix(sext)
            if not target_sc.exists():
                sc.replace(target_sc)
    return dst


def consolidate_same_title(dir_path: Path, raw_stem: str, track_file: Path | None = None) -> Path | None:
    """同一目录内部存在同名多个文件或已有同名子目录时，自动归集到 `<片名>/` 子目录。
    若传入 track_file，返回其归集后的最新文件路径（未归集则返回原 track_file 或 None）。
    """
    base_stem = strip_counter_suffix(sanitize_name(raw_stem, max_len=95, fallback=""))
    if not base_stem or not dir_path.exists():
        return track_file
    sub_dir = dir_path / base_stem
    matches: list[Path] = []
    for item in sorted(dir_path.iterdir()):
        if not item.is_file():
            continue
        if item.suffix.lower() not in _VIDEO_EXTS:
            continue
        if strip_counter_suffix(item.stem) == base_stem:
            matches.append(item)

    if not matches:
        return track_file
    if len(matches) < 2 and not (sub_dir.exists() and sub_dir.is_dir()):
        return track_file

    sub_dir.mkdir(parents=True, exist_ok=True)
    tracked_ino = track_file.stat().st_ino if (track_file and track_file.exists()) else None
    tracked_resolved = track_file.resolve() if track_file else None
    new_tracked = track_file
    for f in matches:
        is_tracked = bool(
            track_file and ((tracked_ino is not None and f.stat().st_ino == tracked_ino) or f.resolve() == tracked_resolved)
        )
        target = unique_dest_path(sub_dir, base_stem, f.suffix)
        moved = move_with_sidecars(f, target)
        if is_tracked:
            new_tracked = moved
    return new_tracked if track_file is not None else sub_dir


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
