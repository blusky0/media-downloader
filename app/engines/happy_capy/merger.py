"""单季短剧无损按时长分段合并工具（FFmpeg concat copy + 章节标记 + 三重校验自动删原分集）。

设计红线：
- 严禁跨季打包：仅在单个 season_dir 目录内执行
- 默认目标时长 60 分钟/卷；相邻分集编码参数不一致时自动切分新卷防花屏/音画不同步
- 写入 MP4 章节标记（第 1 集、第 2 集...）
- 三重校验全部通过才自动删除原分集：
  1) ffmpeg 返回码为 0 且输出文件存在
  2) 合并文件体积 >= 原分集体积之和的 95%
  3) ffprobe 读取的合并总时长与原分集时长之和误差 <= 2.0 秒
- 合并完成后写入 .merge_manifest.json，保留原始集数供追更系统核对
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

_EP_FILE_RE = re.compile(r"^E(\d{1,5})\.(mp4|mkv|mov|m4v)$", re.IGNORECASE)
_MERGED_FILE_RE = re.compile(r"^E\d{1,5}-E\d{1,5}\.mp4$", re.IGNORECASE)
MANIFEST_NAME = ".merge_manifest.json"


def _escape_concat_path(p: Path) -> str:
    return str(p.resolve()).replace("'", "'\\''")


def probe_media_info(file_path: Path, timeout: float = 20.0) -> dict[str, Any] | None:
    """调用 ffprobe 获取视频时长、大小及编码签名（用于无损拼接兼容性判断）。"""
    if not file_path.is_file():
        return None
    try:
        cmd = [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,codec_name,codec_tag_string,width,height,sample_rate,channels",
            "-of", "json",
            str(file_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            return None
        data = json.loads(res.stdout or "{}")
        dur = float((data.get("format") or {}).get("duration") or 0.0)
        v_sig = ("", 0, 0)
        v_tag = ""
        a_sig = ("", "", 0)
        for st in (data.get("streams") or []):
            ctype = st.get("codec_type")
            if ctype == "video" and not v_sig[0]:
                v_sig = (
                    str(st.get("codec_name") or ""),
                    int(st.get("width") or 0),
                    int(st.get("height") or 0),
                )
                v_tag = str(st.get("codec_tag_string") or "")
            elif ctype == "audio" and not a_sig[0]:
                a_sig = (
                    str(st.get("codec_name") or ""),
                    str(st.get("sample_rate") or ""),
                    int(st.get("channels") or 0),
                )
        return {
            "path": file_path,
            "size": int(file_path.stat().st_size),
            "duration": max(0.0, dur),
            "v_tag": v_tag,
            "signature": (v_sig, a_sig),
        }
    except Exception:
        return None


def _build_ffmetadata(group: list[dict[str, Any]]) -> str:
    """生成 MP4 章节标记文件（每集一个精确时间点）。"""
    lines = [";FFMETADATA1"]
    cursor_ms = 0
    for ep in group:
        ep_num = int(ep["ep_num"])
        dur_ms = max(1, int(round(float(ep["duration"]) * 1000)))
        end_ms = cursor_ms + dur_ms
        lines.extend([
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={cursor_ms}",
            f"END={end_ms}",
            f"title=第 {ep_num} 集",
        ])
        cursor_ms = end_ms
    return "\n".join(lines) + "\n"


def _group_episodes(
    probed: list[dict[str, Any]],
    merge_mode: str = "duration",
    merge_value: int = 60,
    max_file_mb: int = 0,
) -> list[list[dict[str, Any]]]:
    """按打包模式（duration / episodes / season）+ 单卷体积上限 + 编码签名兼容性分组（严禁跨季）。"""
    mode = (merge_mode or "duration").strip().lower()
    val = max(1, int(merge_value or 60))
    target_sec = val * 60.0
    max_bytes = max(0, int(max_file_mb or 0)) * 1024 * 1024
    groups: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_dur = 0.0
    cur_size = 0
    cur_sig: Any = None

    for item in probed:
        item_size = int(item.get("size") or 0)
        if not cur:
            cur = [item]
            cur_dur = item["duration"]
            cur_size = item_size
            cur_sig = item["signature"]
            continue
        # 编码参数或视频标签(hvc1/hev1)变化时强制切分新卷，避免 concat copy 花屏、卡顿或音画不同步
        sig_changed = item["signature"] != cur_sig or (item.get("v_tag") and cur[0].get("v_tag") and item.get("v_tag") != cur[0].get("v_tag"))
        size_exceeded = max_bytes > 0 and (cur_size + item_size) > max_bytes
        if mode == "season":
            need_split = sig_changed or size_exceeded
        elif mode == "episodes":
            need_split = sig_changed or size_exceeded or (len(cur) >= val)
        else:  # duration
            need_split = sig_changed or size_exceeded or ((cur_dur + item["duration"]) > target_sec)
        if need_split:
            groups.append(cur)
            cur = [item]
            cur_dur = item["duration"]
            cur_size = item_size
            cur_sig = item["signature"]
        else:
            cur.append(item)
            cur_dur += item["duration"]
            cur_size += item_size
    if cur:
        groups.append(cur)
    return groups


def verify_decode_health(out_file: Path, duration_sec: float, timeout: float = 20.0) -> tuple[bool, str]:
    """对封装后的视频抽检开头/中间/末尾 3 个时间点解码健康度，拦截参数集混拼与 DTS 倒退。"""
    dur = max(0.0, float(duration_sec or 0.0))
    pts = [1.0]
    if dur > 12.0:
        pts.append(round(dur * 0.5, 1))
    if dur > 15.0:
        pts.append(round(dur - 5.0, 1))
    for t in pts:
        try:
            rr = subprocess.run(
                ["ffmpeg", "-v", "error", "-ss", f"{t:.1f}", "-t", "1", "-i", str(out_file), "-f", "null", "-"],
                capture_output=True, text=True, timeout=timeout,
            )
            err_lines = [ln.strip() for ln in (rr.stderr or "").splitlines() if ln.strip()]
            if rr.returncode != 0 or err_lines:
                detail = err_lines[0][:120] if err_lines else f"ffmpeg rc={rr.returncode}"
                return False, f"解码校验失败 @{t:.0f}s：{detail}"
        except Exception as exc:
            return False, f"解码校验异常 @{t:.0f}s：{exc}"
    return True, "ok"


def verify_merged_output(
    out_file: Path,
    source_eps: list[dict[str, Any]],
    min_size_ratio: float = 0.95,
    max_dur_diff_sec: float = 2.0,
) -> tuple[bool, str, dict[str, Any]]:
    """四重校验：文件存在 + 体积 >= 原总和 95% + 时长误差 <= 2.0s + 开头/中间/末尾解码健康抽检。"""
    src_size = sum(int(e["size"]) for e in source_eps)
    src_dur = sum(float(e["duration"]) for e in source_eps)
    if not out_file.is_file():
        return False, "输出文件不存在", {"src_size": src_size, "src_dur": src_dur}
    out_size = int(out_file.stat().st_size)
    if out_size <= 0:
        return False, "输出文件为空", {"src_size": src_size, "out_size": out_size}
    size_ratio = (out_size / src_size) if src_size > 0 else 0.0
    if size_ratio < min_size_ratio:
        return (
            False,
            f"体积校验未通过：{out_size} < {src_size} * {min_size_ratio:.0%} ({size_ratio:.2%})",
            {"src_size": src_size, "out_size": out_size, "size_ratio": round(size_ratio, 4)},
        )
    out_info = probe_media_info(out_file)
    if not out_info or out_info["duration"] <= 0:
        return False, "ffprobe 无法读取合并文件时长", {"src_size": src_size, "out_size": out_size}
    out_dur = float(out_info["duration"])
    dur_diff = abs(out_dur - src_dur)
    if dur_diff > max_dur_diff_sec:
        return (
            False,
            f"时长校验未通过：合并 {out_dur:.2f}s vs 原总和 {src_dur:.2f}s (误差 {dur_diff:.2f}s > {max_dur_diff_sec:.1f}s)",
            {"src_dur": round(src_dur, 2), "out_dur": round(out_dur, 2), "dur_diff": round(dur_diff, 2)},
        )
    dec_ok, dec_msg = verify_decode_health(out_file, out_dur)
    if not dec_ok:
        return (
            False,
            dec_msg,
            {"src_size": src_size, "out_size": out_size, "src_dur": round(src_dur, 2), "out_dur": round(out_dur, 2)},
        )
    return (
        True,
        "ok",
        {
            "src_size": src_size,
            "out_size": out_size,
            "size_ratio": round(size_ratio, 4),
            "src_dur": round(src_dur, 2),
            "out_dur": round(out_dur, 2),
            "dur_diff": round(dur_diff, 2),
            "decode_check": "ok",
        },
    )


def merge_season_dir(
    season_dir: Path,
    target_minutes: int = 60,
    auto_delete_sources: bool = True,
    ffmpeg_timeout: float = 600.0,
    merge_mode: str = "duration",
    merge_value: int | None = None,
    max_file_mb: int = 0,
) -> dict[str, Any]:
    """对单个季目录内的 E01.mp4... 分集执行无损合并，支持按时长 / 按集数 / 整季合一及单卷体积上限分卷。"""
    if not season_dir.is_dir():
        return {"ok": False, "error": f"目录不存在: {season_dir}", "merged_groups": []}
    eff_mode = (merge_mode or "duration").strip().lower()
    if eff_mode not in ("duration", "episodes", "season"):
        eff_mode = "duration"
    eff_val = int(merge_value if merge_value is not None else target_minutes)
    if eff_val < 1:
        eff_val = 30 if eff_mode == "episodes" else 60

    ep_files: list[tuple[int, Path]] = []
    for f in season_dir.iterdir():
        if not f.is_file():
            continue
        m = _EP_FILE_RE.match(f.name)
        if m:
            ep_files.append((int(m.group(1)), f))
    ep_files.sort(key=lambda x: x[0])

    if len(ep_files) < 2:
        return {
            "ok": True,
            "skipped": True,
            "reason": f"可合并分集不足 2 个（当前 {len(ep_files)} 个）",
            "original_ep_count": len(ep_files),
            "merged_groups": [],
            "deleted_files": [],
            "failed_groups": [],
        }

    # 决定编号宽度（<=99 集用 E01-E03，>=100 集用 E001-E030）
    max_ep_num = ep_files[-1][0]
    pad_w = 3 if max_ep_num >= 100 else 2

    probed: list[dict[str, Any]] = []
    probe_failed: list[int] = []
    for ep_num, fp in ep_files:
        info = probe_media_info(fp)
        if info and info["duration"] > 0:
            info["ep_num"] = ep_num
            probed.append(info)
        else:
            probe_failed.append(ep_num)

    if len(probed) < 2:
        return {
            "ok": False,
            "error": f"ffprobe 可解析分集不足 2 个（失败集: {probe_failed}）",
            "original_ep_count": len(ep_files),
            "merged_groups": [],
            "deleted_files": [],
            "failed_groups": [],
        }

    # 若配置了 PC 硬编节点且当前在线空闲，自动把少数异类分辨率/编码统一为该季主流规格；离线则无感降级
    try:
        from .pc_transcode_helper import normalize_outliers_via_pc
        normalize_outliers_via_pc(probed, probe_media_info)
    except Exception:
        pass

    eff_max_mb = max(0, min(int(max_file_mb or 0), 102400))
    groups = _group_episodes(probed, merge_mode=eff_mode, merge_value=eff_val, max_file_mb=eff_max_mb)
    merged_groups: list[dict[str, Any]] = []
    deleted_files: list[str] = []
    failed_groups: list[dict[str, Any]] = []
    kept_single_eps: list[str] = []

    for grp in groups:
        if len(grp) < 2:
            kept_single_eps.append(grp[0]["path"].name)
            continue

        start_ep = int(grp[0]["ep_num"])
        end_ep = int(grp[-1]["ep_num"])
        out_name = f"E{start_ep:0{pad_w}d}-E{end_ep:0{pad_w}d}.mp4"
        out_file = season_dir / out_name
        tmp_out = season_dir / f".{out_name}.merging.mp4"
        concat_txt = season_dir / f".concat_{start_ep}_{end_ep}.txt"
        meta_txt = season_dir / f".ffmeta_{start_ep}_{end_ep}.txt"

        try:
            concat_txt.write_text(
                "\n".join(f"file '{_escape_concat_path(e['path'])}'" for e in grp) + "\n",
                encoding="utf-8",
            )
            meta_txt.write_text(_build_ffmetadata(grp), encoding="utf-8")

            cmd = [
                "ffmpeg", "-y", "-v", "error",
                "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                "-i", str(meta_txt),
                "-map_metadata", "1",
                "-map_chapters", "1",
                "-c", "copy",
                "-movflags", "+faststart",
                str(tmp_out),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=ffmpeg_timeout)
            if proc.returncode != 0:
                if tmp_out.exists():
                    tmp_out.unlink(missing_ok=True)
                failed_groups.append({
                    "range": f"E{start_ep}-E{end_ep}",
                    "reason": f"ffmpeg 失败 (code={proc.returncode}): {(proc.stderr or '')[:200]}",
                })
                continue

            ok, reason, stats = verify_merged_output(tmp_out, grp)
            if not ok:
                tmp_out.unlink(missing_ok=True)
                failed_groups.append({"range": f"E{start_ep}-E{end_ep}", "reason": reason, **stats})
                continue

            # 校验全通过，原子替换目标文件
            tmp_out.replace(out_file)

            grp_deleted: list[str] = []
            if auto_delete_sources:
                for e in grp:
                    try:
                        e["path"].unlink(missing_ok=True)
                        grp_deleted.append(e["path"].name)
                        deleted_files.append(e["path"].name)
                    except OSError:
                        pass

            merged_groups.append({
                "file": out_file.name,
                "start_ep": start_ep,
                "end_ep": end_ep,
                "ep_count": len(grp),
                "deleted_count": len(grp_deleted),
                **stats,
            })
        except Exception as exc:
            tmp_out.unlink(missing_ok=True)
            failed_groups.append({"range": f"E{start_ep}-E{end_ep}", "reason": str(exc)[:200]})
        finally:
            concat_txt.unlink(missing_ok=True)
            meta_txt.unlink(missing_ok=True)

    # 写入/更新合并清单（保留原始总集数，确保删掉原分集后追更计数不丢失）
    manifest_path = season_dir / MANIFEST_NAME
    prev_manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            prev_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            prev_manifest = {}

    orig_count = max(int(prev_manifest.get("original_ep_count") or 0), len(ep_files))
    manifest = {
        "updated_at": int(time.time()),
        "merge_mode": eff_mode,
        "merge_value": eff_val,
        "max_file_mb": eff_max_mb,
        "target_minutes": eff_val if eff_mode == "duration" else int(target_minutes),
        "auto_delete_sources": bool(auto_delete_sources),
        "original_ep_count": orig_count,
        "merged_groups": (prev_manifest.get("merged_groups") or []) + merged_groups,
        "kept_single_eps": kept_single_eps,
        "probe_failed": probe_failed,
    }
    try:
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

    return {
        "ok": len(failed_groups) == 0,
        "original_ep_count": orig_count,
        "merged_groups": merged_groups,
        "deleted_files": deleted_files,
        "kept_single_eps": kept_single_eps,
        "probe_failed": probe_failed,
        "failed_groups": failed_groups,
    }
