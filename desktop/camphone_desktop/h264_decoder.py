"""H.264 decode: Annex-B NAL units -> BGR24 frames via an MJPEG pipe.

Why MJPEG instead of rawvideo:
  rawvideo has no frame markers. If the byte count we read does not match what
  ffmpeg actually wrote (SPS size change, rotation swap, a single dropped byte),
  `_read_exact` waits forever, the stdout pipe fills, ffmpeg blocks on write and
  stops reading stdin -- the feed queue then overflows in a permanent loop
  ("解码积压" + multi-second delay + artifacts). MJPEG is self-delimiting
  (SOI/EOI), so a desync can never deadlock the pipe; we just skip to the next
  JPEG. Cost is one extra re-encode inside ffmpeg (~a few ms at 720p), which is
  far cheaper than the stall.
"""
from __future__ import annotations

import io
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from PIL import Image

# ~100ms at 30fps. Larger queues show up as permanent latency, not smoother video.
MAX_PENDING_ACCESS_UNITS = 3
STDERR_DRAIN_LIMIT = 16
JPEG_READ_CHUNK = 65536
# A stuck/corrupt stream must not grow this buffer without bound.
MAX_JPEG_STAGING = 8 * 1024 * 1024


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
            # Keep a possible partial SOI at the end.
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
    ) -> None:
        self.width = width
        self.height = height
        self._on_frame = on_frame
        self._on_status = on_status
        self._on_need_keyframe = on_need_keyframe

        self._proc: Optional[subprocess.Popen] = None
        self._threads: list[threading.Thread] = []
        self._pending: queue.Queue[bytes] = queue.Queue(maxsize=MAX_PENDING_ACCESS_UNITS)
        self._running = False
        self.last_error = ""
        self.frames_decoded = 0
        self.dropped_units = 0
        self.resyncs = 0
        self._awaiting_key = True
        self._last_key_request = 0.0
        self._last_status = 0.0
        self._last_status_text = ""

    def start(self) -> bool:
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.last_error = "未找到 ffmpeg（H.264 解码需要它）"
            self._status(self.last_error)
            return False

        # q:v 2 is visually transparent for webcam; avoid neighbor/scale filters
        # that made the picture blocky.
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel", "error",
            "-flags", "low_delay",
            "-flush_packets", "1",
            "-probesize", "4096",
            "-analyzeduration", "0",
            "-f", "h264",
            "-i", "pipe:0",
            "-an",
            "-f", "mjpeg",
            "-q:v", "2",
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

        self._running = True
        self._spawn("H264Writer", self._writer_loop)
        self._spawn("H264Reader", self._reader_loop)
        self._spawn("H264Stderr", self._stderr_loop)
        self._spawn("H264Watchdog", self._watchdog_loop)
        self._status(f"H.264 解码已启动（MJPEG 管道 {self.width}x{self.height}）")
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
            self._awaiting_key = False
        try:
            self._pending.put_nowait(data)
        except queue.Full:
            # Drop oldest, keep the newest (usually closer to "now").
            try:
                self._pending.get_nowait()
            except queue.Empty:
                pass
            try:
                self._pending.put_nowait(data)
            except queue.Full:
                pass
            self.dropped_units += 1
            self._request_key("解码积压，已请求关键帧")

    def _writer_loop(self) -> None:
        proc = self._proc
        if not proc or not proc.stdin:
            return
        while self._running:
            try:
                data = self._pending.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                break
        try:
            proc.stdin.close()
        except Exception:
            pass

    def _reader_loop(self) -> None:
        proc = self._proc
        if not proc or not proc.stdout:
            return
        stream = proc.stdout
        buf = bytearray()
        while self._running:
            try:
                chunk = stream.read(JPEG_READ_CHUNK)
            except (ValueError, OSError):
                break
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > MAX_JPEG_STAGING:
                # No SOI/EOI for a long time: drop the staging buffer rather
                # than leak RAM on a corrupt ffmpeg pipe.
                del buf[:-1024]
            for jpg in extract_jpegs(buf):
                frame = self._jpeg_to_bgr(jpg)
                if frame is None:
                    continue
                bgr, w, h = frame
                self.frames_decoded += 1
                # Adopt the stream's real geometry (rotation swaps axes).
                if w != self.width or h != self.height:
                    self.width, self.height = w, h
                try:
                    self._on_frame(bgr, w, h)
                except Exception:
                    pass
        if self._running:
            self._status("H.264 解码进程已结束")

    @staticmethod
    def _jpeg_to_bgr(jpg: bytes) -> Optional[tuple[bytes, int, int]]:
        try:
            image = Image.open(io.BytesIO(jpg))
            image.load()
            if image.mode != "RGB":
                image = image.convert("RGB")
            w, h = image.size
            return image.tobytes("raw", "BGR"), w, h
        except Exception:
            return None

    def _watchdog_loop(self) -> None:
        last = 0
        idle = 0
        while self._running:
            time.sleep(1.0)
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
        count = 0
        for raw in proc.stderr:
            if count >= STDERR_DRAIN_LIMIT:
                continue
            count += 1
            text = raw.decode("utf-8", errors="replace").strip()
            if text:
                self.last_error = text
                self._status(f"ffmpeg: {text}")

    def stop(self) -> None:
        self._running = False
        proc = self._proc
        self._proc = None
        if proc:
            for closer in (
                lambda: proc.stdin and proc.stdin.close(),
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
                except Exception:
                    pass
        for t in self._threads:
            if t.is_alive() and t is not threading.current_thread():
                t.join(timeout=0.5)
        self._threads = []
        while not self._pending.empty():
            try:
                self._pending.get_nowait()
            except queue.Empty:
                break

    def _status(self, message: str) -> None:
        # Rate-limit: a looping resync used to enqueue UI events faster than
        # the Tk pump could drain them (unbounded ui_queue growth).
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
