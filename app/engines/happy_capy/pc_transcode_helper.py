"""PC 硬编节点自动探活与少数异类视频统一转码辅助模块。

设计原则：
- 仅在配置了 pc_transcode_url（环境变量 PC_TRANSCODE_URL 或全局设置 hc_pc_transcode_url）时启用
- 1.5s 快速探活：PC 关机/离线/忙碌/异常时立即返回，无缝降级为原分段无损合并
- 仅处理少数派异类文件（默认占比 <= 35% 且总时长 <= 7200s），避免画质混乱剧集无谓长时间转码
- 音频 -c:a copy 无损保留；转码产物经 ffprobe 校验尺寸与时长通过后才原子替换
"""
from __future__ import annotations

import os
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.config import load_global_settings


def _get_pc_worker_cfg() -> tuple[str, str]:
    g = load_global_settings()
    url = str(g.get("hc_pc_transcode_url") or os.getenv("PC_TRANSCODE_URL") or "").strip().rstrip("/")
    token = str(g.get("hc_pc_transcode_token") or os.getenv("PC_TRANSCODE_TOKEN") or "").strip()
    if url and not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url, token


def probe_pc_worker(base_url: str, timeout: float = 1.5) -> bool:
    if not base_url:
        return False
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as cli:
            r = cli.get(f"{base_url}/health")
            if r.status_code != 200:
                return False
            data = r.json()
            return bool(data.get("ok")) and not bool(data.get("busy"))
    except Exception:
        return False


def transcode_file_via_pc(
    src_path: Path,
    dst_path: Path,
    target_w: int,
    target_h: int,
    codec: str = "hevc",
    base_url: str = "",
    token: str = "",
    timeout: float = 1800.0,
) -> tuple[bool, str]:
    url, tok = base_url, token
    if not url:
        url, tok = _get_pc_worker_cfg()
    if not url:
        return False, "未配置 PC 硬编节点"
    qs: dict[str, str] = {"width": str(target_w), "height": str(target_h), "codec": codec}
    if tok:
        qs["token"] = tok
    endpoint = f"{url}/transcode?{urlencode(qs)}"
    try:
        with httpx.Client(timeout=httpx.Timeout(connect=3.0, read=timeout, write=timeout, pool=10.0), trust_env=False) as cli:
            with src_path.open("rb") as f:
                with cli.stream("POST", endpoint, content=f, headers={"Content-Length": str(src_path.stat().st_size)}) as resp:
                    if resp.status_code != 200:
                        return False, f"PC 节点返回 HTTP {resp.status_code}"
                    with dst_path.open("wb") as out:
                        for chunk in resp.iter_bytes(1024 * 1024):
                            out.write(chunk)
        if not dst_path.is_file() or dst_path.stat().st_size < 1024:
            return False, "输出文件异常"
        return True, str(resp.headers.get("X-Encoder") or "qsv")
    except Exception as exc:
        dst_path.unlink(missing_ok=True)
        return False, str(exc)


def normalize_outliers_via_pc(
    probed: list[dict[str, Any]],
    probe_fn: Any,
    max_outlier_ratio: float = 0.35,
    max_total_sec: float = 7200.0,
) -> list[str]:
    """检测并尝试通过 PC 硬编节点统一少数派异类文件；未启用或 PC 离线时静默跳过。"""
    if len(probed) < 2:
        return []
    g = load_global_settings()
    if g.get("hc_pc_transcode_enabled", True) is False:
        return []
    url, token = _get_pc_worker_cfg()
    if not url:
        return []

    sig_counts = Counter(item["signature"][0] for item in probed if item.get("signature"))
    if len(sig_counts) <= 1:
        return []
    target_v_sig, _ = sig_counts.most_common(1)[0]
    t_codec, t_w, t_h = target_v_sig
    if not t_codec or t_w <= 0 or t_h <= 0:
        return []

    outliers = [it for it in probed if it["signature"][0] != target_v_sig]
    if not outliers:
        return []
    if len(outliers) / len(probed) > max_outlier_ratio:
        return []
    total_dur = sum(float(it.get("duration") or 0.0) for it in outliers)
    if total_dur > max_total_sec:
        return []

    if not probe_pc_worker(url, timeout=1.5):
        return []

    normalized: list[str] = []
    for it in outliers:
        src: Path = it["path"]
        tmp_out = src.with_name(src.stem + ".pc_norm.mp4")
        ok, _enc = transcode_file_via_pc(src, tmp_out, t_w, t_h, t_codec, base_url=url, token=token)
        if not ok:
            tmp_out.unlink(missing_ok=True)
            continue
        new_info = probe_fn(tmp_out)
        if not new_info or new_info["signature"][0] != target_v_sig:
            tmp_out.unlink(missing_ok=True)
            continue
        # 若基准视频带 codec_tag（如 hvc1），强制校验转码产物一致，严禁 hev1/hvc1 混拼
        target_tag = next((x.get("v_tag") for x in probed if x["signature"][0] == target_v_sig and x.get("v_tag")), "")
        if target_tag and new_info.get("v_tag") and new_info.get("v_tag") != target_tag:
            tmp_out.unlink(missing_ok=True)
            continue
        dur_diff = abs(float(new_info["duration"]) - float(it["duration"]))
        if dur_diff > 2.5:
            tmp_out.unlink(missing_ok=True)
            continue
        tmp_out.replace(src)
        it["size"] = new_info["size"]
        it["duration"] = new_info["duration"]
        it["v_tag"] = new_info.get("v_tag", "")
        it["signature"] = new_info["signature"]
        normalized.append(src.name)
    return normalized
