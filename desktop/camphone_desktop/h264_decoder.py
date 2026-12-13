"""Ultra-low-latency H.264 decoder: Annex-B NAL units -> NV12 / BGR24 rawvideo via ffmpeg.

Optimizations over legacy MJPEG / multi-threaded rawvideo pipe:
1. `-threads 1 -flags low_delay`: eliminates FFmpeg's multi-frame
   threading reorder buffer (which previously held 3-16 frames = 100-300ms on
   high-core-count CPUs) while preserving full spec-compliant High Profile
   deblocking and sharpness.
2. Appends an H.264 Access Unit Delimiter (AUD: 00 00 00 01 09 F0) after each
   access unit so ffmpeg's h264_parser flushes the frame immediately instead of
   waiting for the next frame's start code.
3. Optional `nv12` output format cuts pipe bandwidth in half (3.11 MB vs 6.22 MB
   per 1080p frame) and feeds DirectShow NV12 with zero color conversion.
4. Preallocated `bytearray` + `readinto()` eliminates per-frame chunk reallocations.
"""
from __future__ import annotations

import collections
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

# Buffer ~250-500ms to absorb USB burstiness without dropping.
MAX_PENDING_ACCESS_UNITS = 16
STDERR_DRAIN_LIMIT = 16
JPEG_READ_CHUNK = 65536
MAX_JPEG_STAGING = 8 * 1024 * 1024

MAX_FRAME_DIM = 4096

# H.264 Access Unit Delimiter (primary_pic_type = 7: any slice type)
_H264_AUD = b"\x00\x00\x00\x01\x09\xf0"


def nal_types(data: bytes) -> list[int]:
    types: list[int] = []
    i, n = 0, len(data)
    while i + 3 < n:
        if data[i] == 0 and data[i + 1] == 0:
            head = None
            if data[i + 2] == 1:
                head = i + 3
            elif data[i + 2] == 0 and i + 4 < n and data[i + 3] == 1:
                head = i + 4
            if head is not None:
                if head < n:
                    types.append(data[head] & 0x1F)
                i = head
                continue
        i += 1
    return types


def is_keyframe(data: bytes) -> bool:
    return 5 in nal_types(data)


def has_slice(data: bytes) -> bool:
    types = nal_types(data)
    return 1 in types or 5 in types


def has_annexb_start(data: bytes) -> bool:
    return (
        len(data) >= 4
        and data[0] == 0
        and data[1] == 0
        and (data[2] == 1 or (data[2] == 0 and data[3] == 1))
    )


def ensure_annexb(data: bytes) -> bytes:
    """Convert AVCC (4-byte big-endian length prefix) to Annex-B if needed."""
    if not data or has_annexb_start(data):
        return data
    out = bytearray()
    i = 0
    n = len(data)
    converted = False
    while i + 4 <= n:
        length = int.from_bytes(data[i : i + 4], "big")
        i += 4
        if length <= 0 or i + length > n:
            return data
        out.extend(b"\x00\x00\x00\x01")
        out.extend(data[i : i + length])
        i += length
        converted = True
    return bytes(out) if converted and out else data


def extract_jpegs(buf: bytearray) -> list[bytes]:
    """Yield complete JPEGs from a streaming buffer; keep the tail in `buf`."""
    frames: list[bytes] = []
    while True:
        start = buf.find(b"\xff\xd8")
        if start < 0:
            if len(buf) > 1:
                del buf[:-1]
            break
        if start > 0:
            del buf[:start]
        end = buf.find(b"\xff\xd9", 2)
        if end < 0:
            break
        frames.append(bytes(buf[: end + 2]))
        del buf[: end + 2]
    return frames


def find_ffmpeg() -> Optional[str]:
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    roots: list[Path] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        roots.append(Path(sys._MEIPASS))
        roots.append(Path(sys.executable).parent)
    roots.append(Path(__file__).resolve().parent)
    for root in roots:
        for candidate in (root / exe_name, root / "bin" / exe_name, root / "_internal" / exe_name):
            if candidate.exists():
                return str(candidate)
        try:
            for candidate in sorted(root.glob("ffmpeg-*")):
                if candidate.is_file():
                    return str(candidate)
        except Exception:
            pass
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")


class H264Decoder:
    def __init__(
        self,
        width: int,
        height: int,
        on_frame: Callable[[bytes, int, int], None],
        on_status: Optional[Callable[[str], None]] = None,
        on_need_keyframe: Optional[Callable[[], None]] = None,
        output_format: str = "bgr24",
    ) -> None:
        self.width = width
        self.height = height
        self.output_format = "nv12" if output_format.lower() == "nv12" else "bgr24"
        self._on_frame = on_frame
        self._on_status = on_status
        self._on_need_keyframe = on_need_keyframe

        self._proc: Optional[subprocess.Popen] = None
        self._threads: list[threading.Thread] = []
        self._pending: queue.Queue[bytes] = queue.Queue(maxsize=MAX_PENDING_ACCESS_UNITS)
        self._send_times: collections.deque[float] = collections.deque(maxlen=64)
        self._stop_ev = threading.Event()
        self._running = False
        self.last_error = ""
        self.frames_decoded = 0
        self.dropped_units = 0
        self.resyncs = 0
        self.avg_decode_ms = 0.0
        self._awaiting_key = True
        self._last_key_request = 0.0
        self._last_status = 0.0
        self._last_status_text = ""

    def start(self) -> bool:
        if (
            self.width < 16
            or self.height < 16
            or self.width > MAX_FRAME_DIM
            or self.height > MAX_FRAME_DIM
        ):
            self.last_error = f"非法分辨率 {self.width}x{self.height}"
            self._status(self.last_error)
            return False
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.last_error = "未找到 ffmpeg（H.264 解码需要它）"
            self._status(self.last_error)
            return False

        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel", "error",
            "-fflags", "+genpts",
            "-flags", "low_delay",
            "-threads", "1",
            "-flush_packets", "1",
            "-probesize", "4096",
            "-analyzeduration", "0",
            "-f", "h264",
            "-i", "pipe:0",
            "-fps_mode", "passthrough",
            "-an",
            "-sn",
            "-f", "rawvideo",
            "-pix_fmt", self.output_format,
            "pipe:1",
        ]
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                creationflags=creationflags,
            )
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"启动 ffmpeg 失败: {exc}"
            self._status(self.last_error)
            return False

        self._stop_ev.clear()
        self._running = True
        self._spawn("H264Writer", self._writer_loop)
        self._spawn("H264Reader", self._reader_loop)
        self._spawn("H264Stderr", self._stderr_loop)
        self._spawn("H264Watchdog", self._watchdog_loop)
        fmt_tag = "NV12 零转换直通" if self.output_format == "nv12" else "BGR24 直通"
        self._status(f"H.264 极速解码已启动（{fmt_tag} {self.width}x{self.height}）")
        return True

    def _spawn(self, name: str, target) -> None:
        t = threading.Thread(target=target, name=name, daemon=True)
        t.start()
        self._threads.append(t)

    def _request_key(self, reason: str) -> None:
        now = time.time()
        if now - self._last_key_request < 1.0:
            return
        self._last_key_request = now
        self._awaiting_key = True
        self._status(reason)
        if self._on_need_keyframe:
            try:
                self._on_need_keyframe()
            except Exception:
                pass

    def feed(self, data: bytes) -> None:
        if not self._running:
            return
        data = ensure_annexb(data)
        # Parameter sets have no slice: always forward them, even while waiting
        # for an IDR, or the next keyframe arrives without SPS/PPS.
        if self._awaiting_key and has_slice(data) and not is_keyframe(data):
            self.dropped_units += 1
            return
        if is_keyframe(data):
            if self._awaiting_key:
                self.resyncs += 1
            self._awaiting_key = False
        try:
            self._pending.put_nowait(data)
        except queue.Full:
            # Backlog overflow: discard pending units so we never feed a broken GOP,
            # wait for next IDR, and request keyframe from phone.
            while not self._pending.empty():
                try:
                    self._pending.get_nowait()
                    self.dropped_units += 1
                except queue.Empty:
                    break
            self.dropped_units += 1
            self._awaiting_key = True
            self._request_key("解码积压，已请求关键帧")

    def _writer_loop(self) -> None:
        proc = self._proc
        if not proc or not proc.stdin:
            return
        stdin = proc.stdin
        while self._running:
            try:
                data = self._pending.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if has_slice(data):
                    self._send_times.append(time.perf_counter())
                    stdin.write(data + _H264_AUD)
                else:
                    stdin.write(data)
                stdin.flush()
            except (BrokenPipeError, OSError):
                break
        try:
            stdin.close()
        except Exception:
            pass

    def _reader_loop(self) -> None:
        proc = self._proc
        if not proc or not proc.stdout:
            return
        stream = proc.stdout
        if self.output_format == "nv12":
            frame_size = (self.width * self.height * 3) // 2
        else:
            frame_size = self.width * self.height * 3
        # Reusable staging buffer + readinto eliminates fragmented bytearray reallocs
        buf = bytearray(frame_size)
        mv = memoryview(buf)
        while self._running:
            try:
                got = 0
                while got < frame_size and self._running:
                    n = stream.readinto(mv[got:])
                    if not n:
                        break
                    got += n
                if got < frame_size:
                    break
                payload = bytes(buf)
                self.frames_decoded += 1
                if self._send_times:
                    t0 = self._send_times.popleft()
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    if 0.0 <= dt_ms < 500.0:
                        self.avg_decode_ms = (
                            dt_ms if self.avg_decode_ms == 0.0
                            else self.avg_decode_ms * 0.8 + dt_ms * 0.2
                        )
                try:
                    self._on_frame(payload, self.width, self.height)
                except Exception:
                    pass
            except (ValueError, OSError):
                break
        if self._running:
            self._running = False
            self._stop_ev.set()
            self._status("H.264 解码进程已结束")

    def _watchdog_loop(self) -> None:
        last = 0
        idle = 0
        while self._running and not self._stop_ev.wait(1.0):
            if not self._running:
                return
            decoded = self.frames_decoded
            if decoded != last:
                last = decoded
                idle = 0
                continue
            idle += 1
            if idle >= 3 and not self._pending.empty():
                self._request_key("解码器无输出，请求关键帧")

    def _stderr_loop(self) -> None:
        proc = self._proc
        if not proc or not proc.stderr:
            return
        stderr = proc.stderr
        count = 0
        try:
            for raw in stderr:
                if count >= STDERR_DRAIN_LIMIT:
                    continue
                count += 1
                text = raw.decode("utf-8", errors="replace").strip()
                if text:
                    self.last_error = text
                    self._status(f"ffmpeg: {text}")
        except (ValueError, OSError):
            pass

    def stop(self) -> None:
        self._running = False
        self._stop_ev.set()
        proc = self._proc
        self._proc = None
        if proc:
            for closer in (
                lambda: proc.stdin and proc.stdin.close(),
                lambda: proc.stdout and proc.stdout.close(),
                lambda: proc.stderr and proc.stderr.close(),
                lambda: proc.terminate(),
            ):
                try:
                    closer()
                except Exception:
                    pass
            try:
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
        for t in self._threads:
            if t.is_alive() and t is not threading.current_thread():
                t.join(timeout=0.8)
        self._threads = []
        self._send_times.clear()
        while not self._pending.empty():
            try:
                self._pending.get_nowait()
            except queue.Empty:
                break

    def _status(self, message: str) -> None:
        now = time.time()
        if message == self._last_status_text and now - self._last_status < 1.0:
            return
        self._last_status = now
        self._last_status_text = message
        if self._on_status:
            try:
                self._on_status(message)
            except Exception:
                pass
