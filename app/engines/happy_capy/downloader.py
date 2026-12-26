"""后台下载调度器：调用 N_m3u8DL-RE / ffmpeg / HTTP 直连下载（代理跟随后端）。"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx

from app.core.media_meta import consolidate_same_title, unique_dest_path, unique_dir_path

from .client import HappyCapyClient
from .config import DOWNLOAD_DIR, load_settings
from .db import (
    fetch_next_queued,
    get_downloaded_record,
    get_provider_proxy,
    mark_downloaded,
    reset_interrupted_tasks,
    update_task,
)

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_PCT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)%")
_SPEED_RE = re.compile(r"(\d+(?:\.\d+)?\s*(?:KB|MB|GB|B)/s)", re.IGNORECASE)


def sanitize_name(name: str, max_len: int = 120) -> str:
    """清洗非法文件名字符。"""
    cleaned = _INVALID_CHARS.sub(" ", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "untitled"
    return cleaned[:max_len].rstrip(" .")


def build_output_dir(
    provider_title: str,
    category_title: str,
    folder_template: str,
) -> Path:
    """根据模板构建目标保存目录（搜索来源统一回落到组件根目录/原分类，不建搜索关键词碎片目录）。"""
    if folder_template == "flat":
        return DOWNLOAD_DIR
    p_dir = sanitize_name(provider_title, 60)
    if folder_template == "provider" or not category_title:
        return DOWNLOAD_DIR / p_dir
    clean_cat = category_title.strip()
    if clean_cat.startswith(("搜索:", "搜索-")):
        # 搜索结果不建“搜索-关键词”子目录，优先回落到组件默认分类目录
        return DOWNLOAD_DIR / p_dir / "推荐 最新"
    c_dir = sanitize_name(clean_cat.replace(":", "-"), 60)
    return DOWNLOAD_DIR / p_dir / c_dir


def is_from_search(category_title: str) -> bool:
    """判断任务是否来自搜索结果。"""
    c = (category_title or "").strip()
    return c.startswith(("搜索:", "搜索-"))


def extract_search_keyword(category_title: str) -> str:
    """提取干净的搜索关键词。"""
    c = (category_title or "").strip()
    for prefix in ("搜索:", "搜索-"):
        if c.startswith(prefix):
            return sanitize_name(c[len(prefix):], 60) or "其他"
    return sanitize_name(c, 60) or "其他"


def create_search_hardlink(
    src_path: Path,
    keyword: str,
    show_name: str,
) -> str:
    """将已下载文件/剧集目录硬链接到外层唯一的 `搜索/<搜索关键词>/` 下（零额外空间）。"""
    if not src_path.exists():
        return ""
    kw_dir = sanitize_name(keyword or "其他", 60)
    search_root = DOWNLOAD_DIR / "搜索" / kw_dir
    search_root.mkdir(parents=True, exist_ok=True)
    clean_show = sanitize_name(show_name, 100)
    try:
        if src_path.is_dir():
            dst_dir = search_root / clean_show
            if dst_dir.exists() and not dst_dir.is_dir():
                dst_dir = unique_dir_path(search_root, clean_show)
            dst_dir.mkdir(parents=True, exist_ok=True)
            linked = 0
            for f in sorted(src_path.iterdir()):
                if not f.is_file():
                    continue
                dst = dst_dir / f.name
                if dst.exists():
                    if dst.stat().st_ino == f.stat().st_ino:
                        continue
                    dst = unique_dest_path(dst_dir, f.stem, f.suffix)
                os.link(f, dst)
                linked += 1
            return str(dst_dir) if (linked > 0 or dst_dir.exists()) else ""
        else:
            dst = search_root / f"{clean_show}{src_path.suffix}"
            if dst.exists():
                if dst.stat().st_ino == src_path.stat().st_ino:
                    return str(dst)
                dst = unique_dest_path(search_root, clean_show, src_path.suffix)
            os.link(src_path, dst)
            return str(dst)
    except Exception:
        return ""


class DownloadManager:
    """管理后台并发下载任务。"""

    def __init__(self) -> None:
        self._running: dict[int, asyncio.Task[None]] = {}
        self._procs: dict[int, asyncio.subprocess.Process] = {}
        self._canceled: set[int] = set()
        self._loop_task: asyncio.Task[None] | None = None
        self._stopping = False

    def start(self) -> None:
        """启动调度循环。"""
        reset_interrupted_tasks()
        if self._loop_task is None or self._loop_task.done():
            self._stopping = False
            self._loop_task = asyncio.create_task(self._scheduler_loop())

    async def stop(self) -> None:
        """停止调度循环并终止子进程。"""
        self._stopping = True
        for proc in list(self._procs.values()):
            try:
                proc.terminate()
            except Exception:
                pass
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except Exception:
                pass

    def cancel_task(self, task_id: int) -> None:
        """请求取消任务。"""
        self._canceled.add(task_id)
        proc = self._procs.get(task_id)
        if proc and proc.returncode is None:
            try:
                proc.terminate()
            except Exception:
                pass
        update_task(task_id, status="canceled", speed="", error_msg="已手动取消")

    async def _scheduler_loop(self) -> None:
        while not self._stopping:
            try:
                settings = load_settings()
                max_conc = max(1, min(int(settings.get("max_concurrent_downloads", 2)), 6))
                # 清理已结束任务引用
                for tid in list(self._running.keys()):
                    if self._running[tid].done():
                        self._running.pop(tid, None)
                        self._procs.pop(tid, None)

                slots = max_conc - len(self._running)
                if slots > 0:
                    queued = fetch_next_queued(slots)
                    for task in queued:
                        tid = int(task["id"])
                        self._canceled.discard(tid)
                        self._running[tid] = asyncio.create_task(
                            self._execute_task(task, settings)
                        )
            except Exception:
                pass
            await asyncio.sleep(1.0)

    async def _probe_stream_kind(
        self,
        url: str,
        headers: dict[str, str],
        proxy_url: str | None = None,
    ) -> tuple[str, str]:
        """探测最终重定向地址与媒体类型（m3u8 / mp4 / unknown）。"""
        req_headers = {"User-Agent": "Mozilla/5.0"}
        for k, v in headers.items():
            if v:
                req_headers[str(k)] = str(v)
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(15.0),
            "follow_redirects": True,
            "trust_env": False,
        }
        if proxy_url:
            kwargs["proxy"] = proxy_url
        try:
            async with httpx.AsyncClient(**kwargs) as client:
                async with client.stream("GET", url, headers=req_headers) as resp:
                    final_url = str(resp.url)
                    ct = (resp.headers.get("content-type") or "").lower()
                    if "mpegurl" in ct or ".m3u8" in final_url.lower():
                        return "m3u8", final_url
                    if "video/" in ct or ".mp4" in final_url.lower():
                        return "mp4", final_url
                    chunk = await resp.aread()
                    # 只看开头判断是否 #EXTM3U
                    if chunk[:16].lstrip().startswith(b"#EXTM3U"):
                        return "m3u8", final_url
                    return "unknown", final_url
        except Exception:
            if ".m3u8" in url.lower():
                return "m3u8", url
            return "auto", url

    async def _unwrap_playback_json(
        self,
        url: str,
        headers: dict[str, str],
        proxy_url: str | None = None,
    ) -> tuple[str, dict[str, str]]:
        """若地址为后端 /api/v1/playback/ 且返回 JSON，则解包其中的 videoUrl 与 headers。"""
        if "/api/v1/playback/" not in url:
            return url, headers
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(15.0),
            "follow_redirects": True,
            "trust_env": False,
        }
        if proxy_url and not ("192.168." in url or "127.0.0.1" in url or "localhost" in url):
            kwargs["proxy"] = proxy_url
        try:
            async with httpx.AsyncClient(**kwargs) as client:
                resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0", **headers})
                ct = (resp.headers.get("content-type") or "").lower()
                if "json" in ct or resp.text.lstrip().startswith("{"):
                    data = resp.json()
                    vurl = str(data.get("videoUrl") or data.get("url") or "").strip()
                    if vurl:
                        merged_h = dict(headers)
                        for k, v in (data.get("headers") or {}).items():
                            if v:
                                merged_h[str(k)] = str(v)
                        return vurl, merged_h
        except Exception:
            pass
        return url, headers

    async def _download_single_stream(
        self,
        tid: int,
        play_url: str,
        headers: dict[str, str],
        out_dir: Path,
        base_name: str,
        threads: int,
        proxy_url: str,
        ep_label: str = "",
    ) -> Path:
        """下载单个视频流并返回最终输出文件路径。"""
        out_dir.mkdir(parents=True, exist_ok=True)
        target_mp4 = out_dir / f"{base_name}.mp4"
        play_url, headers = await self._unwrap_playback_json(play_url, headers, proxy_url or None)
        use_proxy = proxy_url
        if use_proxy and ("192.168." in play_url or "127.0.0.1" in play_url or "localhost" in play_url):
            use_proxy = ""
        kind, final_url = await self._probe_stream_kind(play_url, headers, use_proxy or None)
        update_task(
            tid,
            status="downloading",
            speed=f"{ep_label}准备中..." if ep_label else "准备中...",
            file_path=str(target_mp4),
            log_tail=f"{ep_label}类型={kind}, 代理={'开启' if use_proxy else '直连/跟随后端'}, 地址={play_url[:100]}",
        )
        if kind == "mp4":
            await self._download_direct_mp4(tid, final_url, headers, target_mp4, use_proxy or None)
        elif shutil.which("N_m3u8DL-RE") and kind in ("m3u8", "auto", "unknown"):
            ok = await self._download_with_n_m3u8dl(
                tid, play_url, headers, out_dir, base_name, threads, use_proxy or None
            )
            if not ok and tid not in self._canceled:
                await self._download_with_ffmpeg(tid, play_url, headers, target_mp4, use_proxy or None)
        else:
            await self._download_with_ffmpeg(tid, play_url, headers, target_mp4, use_proxy or None)

        final_file = target_mp4
        if not final_file.exists():
            for ext in (".mp4", ".mkv", ".ts"):
                cand = out_dir / f"{base_name}{ext}"
                if cand.exists() and cand.stat().st_size > 0:
                    final_file = cand
                    break
        if not final_file.exists() or final_file.stat().st_size == 0:
            raise RuntimeError(f"{ep_label}下载结束但未找到有效输出文件")
        return final_file

    async def _execute_task(self, task: dict[str, Any], settings: dict[str, Any]) -> None:
        tid = int(task["id"])
        provider_id = str(task["provider_id"])
        item_id = str(task["item_id"])
        title = str(task["title"])
        provider_title = str(task["provider_title"])
        category_title = str(task.get("category_title") or "")

        try:
            client = HappyCapyClient(settings["widgets_url"])
            use_proxy = get_provider_proxy(provider_id)
            proxy_url = str(settings.get("proxy_url") or "").strip() if use_proxy else ""
            threads = max(1, min(int(settings.get("segment_threads", 6)), 16))
            out_dir = build_output_dir(
                provider_title,
                category_title,
                str(settings.get("folder_template", "provider_category")),
            )
            out_dir.mkdir(parents=True, exist_ok=True)
            show_name = sanitize_name(title, 100)

            # 1) 黄果短剧：先从详情页获取真实集数，再逐集解析（单集失败自动重试 1 次）
            if provider_id == "huangguo_ai":
                from urllib.parse import urlparse
                from .extras import huangguo_get_episode_count
                episodes: list[dict[str, Any]] = []
                seen_paths: set[str] = set()
                update_task(tid, status="resolving", speed="正在探测剧集数...", progress=1)
                expected_total = await huangguo_get_episode_count(
                    client.base_url, item_id, proxy_url=proxy_url or None
                )
                max_ep = expected_total if expected_total > 0 else 200
                for ep_idx in range(1, max_ep + 1):
                    if tid in self._canceled:
                        return
                    ep_info: dict[str, Any] | None = None
                    last_err: Exception | None = None
                    for attempt in range(2):
                        try:
                            ep_info = await client.resolve_stream_info(provider_id, item_id, ep_idx)
                            break
                        except FileNotFoundError as exc:
                            last_err = exc
                            if attempt == 0 and expected_total > 0 and ep_idx <= expected_total:
                                await asyncio.sleep(0.8)
                                continue
                            break
                        except Exception as exc:
                            last_err = exc
                            if attempt == 0:
                                await asyncio.sleep(0.8)
                                continue
                            break
                    if ep_info is None:
                        if ep_idx == 1 and last_err is not None:
                            raise last_err
                        if expected_total > 0 and ep_idx < expected_total:
                            continue
                        break
                    ep_path = urlparse(ep_info["url"]).path
                    if ep_path in seen_paths:
                        break
                    seen_paths.add(ep_path)
                    episodes.append(ep_info)
            else:
                # 2) 标准后端组件：直接读取 seasons[].episodes[] 全部分集
                episodes = await client.get_all_episodes(provider_id, item_id)

            if not episodes:
                raise RuntimeError("未解析到任何可播放分集")

            # 单集模式：无数字 ID 后缀，同目录撞名使用 (2) 并在同目录自动归集
            if len(episodes) == 1:
                ep = episodes[0]
                done_rec = get_downloaded_record(provider_id, item_id)
                if done_rec and not bool(task.get("force")):
                    existing_fp = Path(str(done_rec["file_path"]))
                    if existing_fp.is_file() and existing_fp.stat().st_size > 1024:
                        link_note = ""
                        if is_from_search(category_title):
                            lp = create_search_hardlink(existing_fp, extract_search_keyword(category_title), show_name)
                            if lp:
                                link_note = "（已硬链接至搜索目录）"
                        update_task(
                            tid, status="completed", progress=100, speed=f"已存在跳过{link_note}",
                            file_path=str(existing_fp), file_size=existing_fp.stat().st_size, error_msg="",
                        )
                        return

                target_file = unique_dest_path(out_dir, show_name, ".mp4")
                final_file = await self._download_single_stream(
                    tid, ep["url"], ep["headers"], out_dir, target_file.stem, threads, proxy_url
                )
                size = final_file.stat().st_size
                final_file = consolidate_same_title(out_dir, show_name, track_file=final_file) or final_file
                link_note = ""
                if is_from_search(category_title):
                    lp = create_search_hardlink(final_file, extract_search_keyword(category_title), show_name)
                    if lp:
                        link_note = "（已硬链接至搜索目录）"
                mark_downloaded(provider_id, item_id, title, str(final_file), size, episode_count=1)
                update_task(
                    tid, status="completed", progress=100, speed=f"完成{link_note}",
                    file_path=str(final_file), file_size=size, error_msg="",
                )
                return

            # 多集模式：仅同一 (provider_id, item_id) 复用原剧集目录；不同 ID 重名用 (2)
            done_rec = get_downloaded_record(provider_id, item_id)
            if done_rec and Path(str(done_rec.get("file_path") or "")).is_dir():
                series_dir = Path(str(done_rec["file_path"]))
            elif task.get("file_path") and Path(str(task["file_path"])).is_dir():
                series_dir = Path(str(task["file_path"]))
            else:
                series_dir = unique_dir_path(out_dir, show_name)
            series_dir.mkdir(parents=True, exist_ok=True)
            total_eps = len(episodes)
            total_size = 0
            ok_cnt = 0
            skip_cnt = 0
            failed_eps: list[int] = []

            update_task(
                tid, status="downloading", progress=1,
                speed=f"共 {total_eps} 集，开始逐集下载",
                file_path=str(series_dir),
            )
            for idx, ep in enumerate(episodes, 1):
                if tid in self._canceled:
                    return
                ep_num = int(ep.get("episode_number") or idx)
                ep_name = f"E{ep_num:02d}"
                ep_label = f"[{idx}/{total_eps}集] "
                existing = series_dir / f"{ep_name}.mp4"
                if existing.exists() and existing.stat().st_size > 4096:
                    skip_cnt += 1
                    total_size += existing.stat().st_size
                    ok_cnt += 1
                    update_task(
                        tid,
                        progress=round(idx * 100.0 / total_eps, 1),
                        speed=f"{ep_label}已存在跳过",
                        file_size=total_size,
                    )
                    continue
                try:
                    f = await self._download_single_stream(
                        tid, ep["url"], ep["headers"], series_dir, ep_name, threads, proxy_url, ep_label=ep_label
                    )
                    total_size += f.stat().st_size
                    ok_cnt += 1
                    update_task(
                        tid,
                        progress=round(idx * 100.0 / total_eps, 1),
                        speed=f"{ep_label}完成",
                        file_size=total_size,
                    )
                except Exception as ep_exc:
                    failed_eps.append(ep_num)
                    update_task(
                        tid,
                        log_tail=f"{ep_label}失败: {str(ep_exc)[:150]}",
                    )

            if tid in self._canceled:
                return

            if failed_eps:
                update_task(
                    tid,
                    status="failed",
                    progress=round(ok_cnt * 100.0 / total_eps, 1),
                    speed=f"完成 {ok_cnt}/{total_eps} 集（失败 {len(failed_eps)}）",
                    file_path=str(series_dir),
                    file_size=total_size,
                    error_msg=f"部分集下载失败（重试将自动跳过已下载集）: {failed_eps[:20]}",
                )
            else:
                link_note = ""
                if is_from_search(category_title):
                    lp = create_search_hardlink(series_dir, extract_search_keyword(category_title), show_name)
                    if lp:
                        link_note = "，已硬链接至搜索目录"
                mark_downloaded(provider_id, item_id, title, str(series_dir), total_size, episode_count=ok_cnt)
                update_task(
                    tid,
                    status="completed",
                    progress=100,
                    speed=f"全部完成（共 {total_eps} 集，跳过 {skip_cnt} 集{link_note}）",
                    file_path=str(series_dir),
                    file_size=total_size,
                    error_msg="",
                )
        except Exception as exc:
            if tid in self._canceled:
                return
            update_task(
                tid,
                status="failed",
                speed="",
                error_msg=str(exc)[:500],
            )

    async def _download_direct_mp4(
        self,
        tid: int,
        url: str,
        headers: dict[str, str],
        target: Path,
        proxy_url: str | None = None,
    ) -> None:
        tmp = target.with_suffix(".mp4.part")
        req_headers = {"User-Agent": "Mozilla/5.0"}
        for k, v in headers.items():
            if v:
                req_headers[str(k)] = str(v)

        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(connect=20.0, read=60.0, write=30.0, pool=20.0),
            "follow_redirects": True,
            "trust_env": False,
        }
        if proxy_url:
            kwargs["proxy"] = proxy_url
        async with httpx.AsyncClient(**kwargs) as client:
            async with client.stream("GET", url, headers=req_headers) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                downloaded = 0
                last_report = 0
                with tmp.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(chunk_size=262144):
                        if tid in self._canceled:
                            tmp.unlink(missing_ok=True)
                            return
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if downloaded - last_report >= 1024 * 1024:
                            pct = round(downloaded * 100.0 / total, 1) if total > 0 else 0
                            update_task(
                                tid,
                                progress=min(99.0, pct),
                                file_size=downloaded,
                                speed=f"{downloaded / (1024*1024):.1f} MB",
                            )
                            last_report = downloaded
        tmp.replace(target)

    async def _download_with_n_m3u8dl(
        self,
        tid: int,
        url: str,
        headers: dict[str, str],
        out_dir: Path,
        base_name: str,
        threads: int,
        proxy_url: str | None = None,
    ) -> bool:
        tmp_dir = Path("/tmp/hc_dl") / f"task_{tid}"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            "N_m3u8DL-RE",
            url,
            "--save-dir", str(out_dir),
            "--tmp-dir", str(tmp_dir),
            "--save-name", base_name,
            "--thread-count", str(threads),
            "--download-retry-count", "3",
            "--auto-select",
            "--del-after-done",
            "--no-ansi-color",
            "--mux-after-done", "format=mp4",
        ]
        if proxy_url:
            cmd.extend(["--custom-proxy", proxy_url])
        else:
            cmd.append("--use-system-proxy=false")
        for k, v in headers.items():
            if v:
                cmd.extend(["--header", f"{k}: {v}"])

        env = dict(os.environ)
        env.pop("http_proxy", None)
        env.pop("https_proxy", None)
        env.pop("HTTP_PROXY", None)
        env.pop("HTTPS_PROXY", None)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        self._procs[tid] = proc
        lines: list[str] = []
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            lines.append(line)
            if len(lines) > 12:
                lines.pop(0)
            fields: dict[str, Any] = {"log_tail": "\n".join(lines[-5:])}
            mp = _PCT_RE.search(line)
            if mp:
                try:
                    pct = float(mp.group(1))
                    if 0 <= pct <= 100:
                        fields["progress"] = min(99.0, pct)
                except ValueError:
                    pass
            ms = _SPEED_RE.search(line)
            if ms:
                fields["speed"] = ms.group(1)
            update_task(tid, **fields)

        rc = await proc.wait()
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return rc == 0

    async def _download_with_ffmpeg(
        self,
        tid: int,
        url: str,
        headers: dict[str, str],
        target: Path,
        proxy_url: str | None = None,
    ) -> None:
        header_str = "".join(f"{k}: {v}\r\n" for k, v in headers.items() if v)
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "warning"]
        if proxy_url:
            cmd.extend(["-http_proxy", proxy_url])
        if header_str:
            cmd.extend(["-headers", header_str])
        cmd.extend(["-i", url, "-c", "copy", "-bsf:a", "aac_adtstoasc", str(target)])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        self._procs[tid] = proc
        lines: list[str] = []
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                lines.append(line)
                if len(lines) > 8:
                    lines.pop(0)
                update_task(tid, log_tail="\n".join(lines[-5:]))
        rc = await proc.wait()
        if rc != 0:
            raise RuntimeError(f"ffmpeg 退出码 {rc}: {' | '.join(lines[-3:])}")
