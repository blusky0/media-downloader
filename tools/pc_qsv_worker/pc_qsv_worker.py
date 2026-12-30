"""PC 轻量核显硬编节点（零第三方依赖，Intel QSV hevc_qsv + 低优先级不卡前台）。

接口：
- GET  /health                  探活与空闲状态
- POST /transcode?width=1920&height=1080&codec=hevc&token=...
  请求体为原始视频字节流，响应体为统一规格后的 MP4 字节流（音频 -c:a copy 无损保留）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
HOST = os.getenv("PC_WORKER_HOST", "0.0.0.0")
PORT = int(os.getenv("PC_WORKER_PORT", "8795"))
AUTH_TOKEN = os.getenv("PC_WORKER_TOKEN", "").strip()
FFMPEG_BIN = os.getenv("FFMPEG_BIN", "").strip() or shutil.which("ffmpeg") or "ffmpeg"
FFPROBE_BIN = os.getenv("FFPROBE_BIN", "").strip() or shutil.which("ffprobe") or "ffprobe"
TEMP_DIR = Path(os.getenv("PC_WORKER_TMP", str(HERE / "tmp")))
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000

_LOCK = threading.Lock()
_BUSY = False
_STATS = {"jobs_ok": 0, "jobs_err": 0, "last_sec": 0.0}


def _probe_wh(fp: Path) -> tuple[int, int]:
    try:
        r = subprocess.run(
            [FFPROBE_BIN, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(fp)],
            capture_output=True, text=True, timeout=15,
        )
        if r.returncode == 0 and "x" in r.stdout:
            w_s, h_s = r.stdout.strip().splitlines()[0].split("x", 1)
            return int(w_s), int(h_s)
    except Exception:
        pass
    return 0, 0


def _build_vf(in_w: int, in_h: int, target_w: int, target_h: int) -> str:
    # 仅差几个像素（如 1922x1080 -> 1920x1080）优先居中微裁，避免画面缩放模糊
    if in_w >= target_w and in_h >= target_h and (in_w - target_w) <= 8 and (in_h - target_h) <= 8:
        return f"crop={target_w}:{target_h}:(iw-{target_w})/2:(ih-{target_h})/2,format=nv12"
    return f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,format=nv12"


def _run_transcode(src: Path, dst: Path, target_w: int, target_h: int, codec: str) -> tuple[bool, str, str]:
    in_w, in_h = _probe_wh(src)
    vf = _build_vf(in_w, in_h, target_w, target_h)
    use_hevc = codec.lower() in ("hevc", "h265", "x265")
    enc_candidates = (
        [("hevc_qsv", ["-c:v", "hevc_qsv", "-tag:v", "hvc1", "-global_quality", "25", "-look_ahead", "0"]),
         ("libx265", ["-c:v", "libx265", "-tag:v", "hvc1", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p"])]
        if use_hevc
        else [("h264_qsv", ["-c:v", "h264_qsv", "-global_quality", "23"]),
              ("libx264", ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p"])]
    )
    creationflags = BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    last_err = ""
    for enc_name, enc_args in enc_candidates:
        if dst.exists():
            dst.unlink(missing_ok=True)
        cmd = [
            FFMPEG_BIN, "-hide_banner", "-y", "-i", str(src),
            "-vf", vf, *enc_args,
            "-c:a", "copy", "-movflags", "+faststart",
            str(dst),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, creationflags=creationflags)
        if r.returncode == 0 and dst.is_file() and dst.stat().st_size > 1024:
            return True, enc_name, ""
        last_err = (r.stderr or "")[-300:]
    return False, "", last_err


class WorkerHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _send_json(self, code: int, obj: dict[str, object]) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _check_token(self, qs: dict[str, list[str]]) -> bool:
        if not AUTH_TOKEN:
            return True
        got = (qs.get("token", [""])[0] or self.headers.get("X-Token") or "").strip()
        return got == AUTH_TOKEN

    def do_GET(self) -> None:
        sp = urlsplit(self.path)
        if sp.path == "/health":
            self._send_json(200, {
                "ok": True,
                "busy": _BUSY,
                "encoder": "hevc_qsv",
                "ffmpeg": bool(shutil.which(FFMPEG_BIN) or Path(FFMPEG_BIN).is_file()),
                "stats": _STATS,
            })
            return
        self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        global _BUSY
        sp = urlsplit(self.path)
        if sp.path != "/transcode":
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        qs = parse_qs(sp.query)
        if not self._check_token(qs):
            self._send_json(401, {"ok": False, "error": "invalid token"})
            return
        if not _LOCK.acquire(blocking=False):
            self._send_json(429, {"ok": False, "error": "worker busy"})
            return
        _BUSY = True
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        src_fd, src_name = tempfile.mkstemp(prefix="in_", suffix=".mp4", dir=TEMP_DIR)
        os.close(src_fd)
        src = Path(src_name)
        dst = src.with_name(src.stem + "_out.mp4")
        t0 = time.time()
        try:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                self._send_json(400, {"ok": False, "error": "empty body"})
                return
            target_w = max(160, min(7680, int(qs.get("width", ["1920"])[0])))
            target_h = max(160, min(4320, int(qs.get("height", ["1080"])[0])))
            codec = str(qs.get("codec", ["hevc"])[0] or "hevc")
            rem = length
            with src.open("wb") as f:
                while rem > 0:
                    chunk = self.rfile.read(min(1024 * 1024, rem))
                    if not chunk:
                        break
                    f.write(chunk)
                    rem -= len(chunk)
            ok, enc_used, err = _run_transcode(src, dst, target_w, target_h, codec)
            if not ok:
                _STATS["jobs_err"] += 1
                self._send_json(500, {"ok": False, "error": f"transcode failed: {err}"})
                return
            dt = round(time.time() - t0, 2)
            _STATS["jobs_ok"] += 1
            _STATS["last_sec"] = dt
            out_size = dst.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(out_size))
            self.send_header("X-Encoder", enc_used)
            self.send_header("X-Elapsed-Sec", str(dt))
            self.end_headers()
            with dst.open("rb") as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except Exception as exc:
            _STATS["jobs_err"] += 1
            self._send_json(500, {"ok": False, "error": str(exc)})
        finally:
            src.unlink(missing_ok=True)
            dst.unlink(missing_ok=True)
            _BUSY = False
            _LOCK.release()


def main() -> None:
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer((HOST, PORT), WorkerHandler)
    if sys.stdout is not None:
        try:
            print(f"[pc-qsv-worker] listening on http://{HOST}:{PORT} | ffmpeg={FFMPEG_BIN}")
        except Exception:
            pass
    srv.serve_forever()


if __name__ == "__main__":
    main()
