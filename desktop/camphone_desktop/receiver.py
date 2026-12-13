"""Stream receiver: TCP client to Android server, JPEG decode via Pillow."""
from __future__ import annotations

import io
import json
import socket
import threading
import time
from typing import Callable, Optional

from PIL import Image

from . import protocol
from .h264_decoder import H264Decoder
from .protocol import ProtocolError, SocketReader

# Callback receives a PIL RGB Image.
FrameCallback = Callable[[Image.Image], None]


class StreamReceiver:
    def __init__(self) -> None:
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._reader = SocketReader()
        self._running = False
        self._streaming = False
        self._decoder: Optional[H264Decoder] = None
        self._decoder_size: tuple[int, int] = (0, 0)

        self.on_frame: Optional[FrameCallback] = None
        # Zero-blocking MJPEG raw-bytes handoff: (jpeg_bytes, width, height).
        # Preferred over synchronous on_frame decode so TCP recv() never stalls
        # and MJPEG latency never accumulates into multi-second backlogs.
        self.on_mjpeg_frame: Optional[Callable[[bytes, int, int], None]] = None
        # H.264 NV12 zero-conversion fast path (preferred over on_raw_frame when set).
        self.on_nv12_frame: Optional[Callable[[bytes, int, int], None]] = None
        # H.264 BGR24 path: (bgr24_bytes, width, height). Preferred over on_frame when set.
        self.on_raw_frame: Optional[Callable[[bytes, int, int], None]] = None
        self.on_status: Optional[Callable[[str], None]] = None
        self.on_connected: Optional[Callable[[dict], None]] = None
        self.on_disconnected: Optional[Callable[[], None]] = None
        self.on_settings: Optional[Callable[[dict], None]] = None

        self.device_info: dict = {}
        self.remote_settings: dict = {}
        self.stream_width: int = 0
        self.stream_height: int = 0
        self.active_codec: str = ""
        self.last_error: str = ""
        self.frames_received = 0
        self.measured_fps = 0.0
        self.measured_rtt_ms = 0.0
        self.measured_bitrate_mbps = 0.0
        self.measured_decode_ms = 0.0
        self.connected = False
        self.streaming = False

        self._fps_window = 0
        self._fps_t0 = 0.0
        self._bytes_window = 0
        self._bytes_t0 = 0.0
        self._send_lock = threading.Lock()
        # Bumped on every connect/disconnect. A leftover _loop from a previous
        # session must not clear the new connection or fire on_disconnected.
        self._generation = 0

    def _send(self, msg_type: int, payload: bytes = b"") -> None:
        """Serialize all socket writes (PONG / SETTINGS / STOP / PING)."""
        sock = self._sock
        if sock is None:
            return
        with self._send_lock:
            try:
                protocol.send_message(sock, msg_type, payload)
            except OSError:
                pass

    def connect(
        self,
        host: str,
        port: int,
        width: int = 1280,
        height: int = 720,
        fps: int = 30,
        camera: str = "BACK",
        jpeg_quality: int = 80,
        bitrate_kbps: Optional[int] = None,
        flash: bool = False,
        mirror: bool = False,
        codec: str = "H264",
        timeout: float = 5.0,
        pairing_pin: str = "",
    ) -> None:
        self.disconnect()
        self._reader.reset()
        self._status(f"正在连接 {host}:{port} ...")
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(10.0)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # Keep TCP receive buffer tight so live frames never pile up in the kernel.
        # MJPEG frames are smaller and independent, so 64KB prevents dozens of stale
        # JPEGs from queuing in Windows TCP buffers; H.264 uses 256KB for 1080p IDRs.
        try:
            rcv_buf = 64 * 1024 if codec.upper() == "MJPEG" else 256 * 1024
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcv_buf)
        except OSError:
            pass
        self._sock = sock
        self._send_lock = threading.Lock()

        try:
            hello_body = {
                "version": protocol.VERSION,
                "client": "desktop",
                "name": "CameraPhone Desktop",
            }
            if pairing_pin:
                hello_body["pin"] = pairing_pin.strip()
            protocol.send_json(sock, protocol.TYPE_HELLO, hello_body)
            hello = self._wait_for(
                sock, {protocol.TYPE_HELLO_ACK, protocol.TYPE_ERROR}, timeout_s=12.0
            )
            if hello.type == protocol.TYPE_ERROR:
                raise ProtocolError(hello.payload.decode("utf-8", errors="replace"))
            if hello.type != protocol.TYPE_HELLO_ACK:
                raise ProtocolError(f"expected HELLO_ACK, got 0x{hello.type:02x}")
            self.device_info = protocol.parse_hello(hello.payload)
            self.connected = True
            if self.on_connected:
                self.on_connected(self.device_info)

            if bitrate_kbps is None:
                if codec.upper() == "H264":
                    # Hardware AVC at 720p30 looks soft under 4Mbps CBR baseline.
                    bitrate_kbps = max(6000, protocol.estimate_bitrate_kbps(width, height, fps, 70))
                else:
                    bitrate_kbps = protocol.estimate_bitrate_kbps(width, height, fps, jpeg_quality)

            protocol.send_json(
                sock,
                protocol.TYPE_START_STREAM,
                {
                    "width": width,
                    "height": height,
                    "fps": fps,
                    "camera": camera,
                    "codec": codec,
                    "jpeg_quality": jpeg_quality,
                    "bitrate_kbps": bitrate_kbps,
                    "flash": flash,
                    "mirror": mirror,
                },
            )

            status_msg = self._wait_for(
                sock, {protocol.TYPE_STREAM_STATUS, protocol.TYPE_ERROR}, timeout_s=12.0
            )
            if status_msg.type == protocol.TYPE_STREAM_STATUS:
                status = json.loads(status_msg.payload.decode("utf-8"))
                if not status.get("ok", False):
                    raise ProtocolError(status.get("error", "stream rejected"))
                self.stream_width = int(status.get("width", width) or width)
                self.stream_height = int(status.get("height", height) or height)
                self.active_codec = str(status.get("codec", codec) or codec).upper()
                self._status(
                    f"已开始推流 {self.stream_width}x{self.stream_height}"
                    f"@{status.get('fps', fps)} {self.active_codec}"
                )
            elif status_msg.type == protocol.TYPE_ERROR:
                raise ProtocolError(status_msg.payload.decode("utf-8", errors="replace"))

            self._streaming = True
            self.streaming = True
            self._running = True
            self._fps_window = 0
            self._fps_t0 = time.monotonic()
            self._bytes_window = 0
            self._bytes_t0 = time.monotonic()
            self.measured_rtt_ms = 0.0
            self.measured_bitrate_mbps = 0.0
            self.measured_decode_ms = 0.0
            gen = self._generation
            self._thread = threading.Thread(
                target=self._loop, args=(gen, sock), name="StreamReceiver", daemon=True
            )
            self._thread.start()
        except Exception:
            # Leave the UI in a clean "not connected" state so the next click
            # retries the handshake instead of taking the disconnect path.
            self._generation += 1
            self.connected = False
            self.streaming = False
            self._running = False
            self._streaming = False
            try:
                sock.close()
            except OSError:
                pass
            self._sock = None
            raise

    def _wait_for(self, sock: socket.socket, expected: set[int], timeout_s: float = 12.0):
        """Read messages until one of `expected` arrives; answer PING and surface SETTINGS."""
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            remaining = max(0.2, deadline - time.time())
            sock.settimeout(min(remaining, 2.0))
            msg = self._reader.read_message(sock)
            if msg.type == protocol.TYPE_PING:
                self._send(protocol.TYPE_PONG, msg.payload)
                continue
            if msg.type == protocol.TYPE_PONG:
                continue
            if msg.type == protocol.TYPE_SETTINGS:
                self._handle_settings(msg.payload)
                if protocol.TYPE_SETTINGS in expected:
                    return msg
                continue
            if msg.type == protocol.TYPE_LOG:
                text = msg.payload.decode("utf-8", errors="replace")
                self._status(text)
                continue
            if msg.type in expected:
                return msg
            raise ProtocolError(f"unexpected message 0x{msg.type:02x} during handshake")
        raise TimeoutError("等待手机响应超时，请确认手机服务已启动")

    def _handle_settings(self, payload: bytes) -> None:
        try:
            data = json.loads(payload.decode("utf-8"))
        except Exception:
            return
        self.remote_settings = data
        if self.on_settings:
            try:
                self.on_settings(data)
            except Exception:
                pass

    def send_settings(self, data: dict) -> None:
        if not self.connected:
            return
        sock = self._sock
        if sock is None:
            return
        with self._send_lock:
            try:
                protocol.send_json(sock, protocol.TYPE_SETTINGS, data)
            except OSError:
                pass

    def send_stop(self) -> None:
        self._send(protocol.TYPE_STOP_STREAM)

    def request_keyframe(self) -> None:
        """Ask the phone for an IDR so the decoder can restart from a clean reference."""
        self._send(protocol.TYPE_REQUEST_KEYFRAME)

    def send_ping(self) -> None:
        self._send(protocol.TYPE_PING, int(time.time() * 1000).to_bytes(8, "big"))

    def _loop(self, generation: int, sock: socket.socket) -> None:
        if sock is None:
            return
        last_recv = time.monotonic()
        last_ping = time.monotonic() - 1.5  # measure RTT right after stream starts
        try:
            while self._running and generation == self._generation:
                now_mono = time.monotonic()
                if now_mono - last_ping >= 2.0:
                    self.send_ping()
                    last_ping = now_mono
                try:
                    sock.settimeout(1.0)
                    msg = self._reader.read_message(sock)
                    last_recv = time.monotonic()
                except socket.timeout:
                    # Partial data stays in SocketReader buffer — do not drop the connection.
                    now = time.monotonic()
                    if now - last_recv > protocol.IDLE_TIMEOUT_S:
                        raise ConnectionError(
                            f"空闲超时：{int(protocol.IDLE_TIMEOUT_S)} 秒未收到手机数据"
                        )
                    if now - last_ping >= 2.0:
                        self.send_ping()
                        last_ping = now
                    continue
                if generation != self._generation:
                    return
                if msg.type == protocol.TYPE_VIDEO_FRAME:
                    self._tick_bytes(len(msg.payload))
                    header, data = protocol.parse_video_frame(msg.payload)
                    if header.codec == protocol.CODEC_H264:
                        try:
                            self._feed_h264(header, data)
                        except Exception as exc:
                            # Never let a decoder glitch tear down the TCP session.
                            self._status(f"H.264 送入失败: {exc}")
                        continue
                    if header.codec != protocol.CODEC_MJPEG:
                        continue
                    # Fast non-blocking MJPEG handoff: keep TCP socket completely drained
                    # so a slow Pillow decode / VCam push never piles up 10+s of JPEGs.
                    if self.on_mjpeg_frame is not None:
                        try:
                            self.on_mjpeg_frame(data, header.width, header.height)
                        except Exception:
                            pass
                        continue
                    try:
                        t_dec = time.perf_counter()
                        image = Image.open(io.BytesIO(data))
                        if (
                            image.width <= 0
                            or image.height <= 0
                            or image.width > 4096
                            or image.height > 4096
                        ):
                            continue
                        image.load()
                        frame = image if image.mode == "RGB" else image.convert("RGB")
                        dec_ms = (time.perf_counter() - t_dec) * 1000.0
                        self.record_mjpeg_decoded(dec_ms)
                    except Exception:
                        continue
                    if self.on_frame:
                        self.on_frame(frame)
                elif msg.type == protocol.TYPE_PING:
                    self._send(protocol.TYPE_PONG, msg.payload)
                elif msg.type == protocol.TYPE_PONG:
                    if len(msg.payload) >= 8:
                        sent_ms = int.from_bytes(msg.payload[:8], "big")
                        rtt = time.time() * 1000.0 - float(sent_ms)
                        if 0.0 <= rtt < 5000.0:
                            rtt = max(0.5, rtt)
                            self.measured_rtt_ms = (
                                rtt if self.measured_rtt_ms <= 0.0
                                else (self.measured_rtt_ms * 0.65 + rtt * 0.35)
                            )
                    continue
                elif msg.type == protocol.TYPE_SETTINGS:
                    self._handle_settings(msg.payload)
                elif msg.type == protocol.TYPE_ERROR:
                    self.last_error = msg.payload.decode("utf-8", errors="replace")
                    self._status(f"设备错误: {self.last_error}")
                elif msg.type == protocol.TYPE_LOG:
                    text = msg.payload.decode("utf-8", errors="replace")
                    self._status(text)
                elif msg.type == protocol.TYPE_STREAM_STATUS:
                    try:
                        status = json.loads(msg.payload.decode("utf-8"))
                        if not status.get("ok", True) and not status.get("stopped", False):
                            self.last_error = status.get("error", "stream rejected")
                            self._status(f"设备错误: {self.last_error}")
                        elif status.get("ok", False):
                            self._apply_stream_size(status)
                    except Exception:
                        pass
        except (ConnectionError, OSError, ProtocolError) as exc:
            if self._running and generation == self._generation:
                self.last_error = str(exc)
                self._status(f"连接结束: {exc}")
        except Exception as exc:
            if self._running and generation == self._generation:
                self.last_error = str(exc)
                self._status(f"接收异常: {exc}")
        finally:
            # Stale threads must not reset a newer connection.
            if generation != self._generation:
                return
            self.connected = False
            self.streaming = False
            self._running = False
            self._stop_decoder()
            if self.on_disconnected:
                try:
                    self.on_disconnected()
                except Exception:
                    pass

    def record_mjpeg_decoded(self, dec_ms: float) -> None:
        """Update FPS & decode latency telemetry from the async MJPEG decode worker."""
        self.frames_received += 1
        self._tick_fps()
        if dec_ms >= 0.0:
            self.measured_decode_ms = (
                dec_ms
                if self.measured_decode_ms <= 0.0
                else (self.measured_decode_ms * 0.8 + dec_ms * 0.2)
            )

    def _apply_stream_size(self, status: dict) -> None:
        """Adopt the phone's resolved resolution; it can differ from the request."""
        try:
            width = int(status.get("width", 0) or 0)
            height = int(status.get("height", 0) or 0)
        except (TypeError, ValueError):
            return
        if width <= 0 or height <= 0:
            return
        codec = str(status.get("codec", "") or "").upper()
        if codec:
            self.active_codec = codec
        if (width, height) == (self.stream_width, self.stream_height):
            return
        first = self.stream_width == 0
        self.stream_width, self.stream_height = width, height
        if first:
            return
        self._status(f"分辨率修正为 {width}x{height}")

    def _feed_h264(self, header, data: bytes) -> None:
        """Hand an Annex-B access unit to ffmpeg, restarting it if the size changes."""
        if not self._ensure_decoder(header.width, header.height):
            return
        decoder = self._decoder
        if decoder is not None:
            decoder.feed(data)

    def _ensure_decoder(self, width: int, height: int) -> bool:
        if width < 16 or height < 16 or width > 4096 or height > 4096:
            return False
        want_fmt = "nv12" if self.on_nv12_frame is not None else "bgr24"
        if (
            self._decoder is not None
            and self._decoder_size == (width, height)
            and self._decoder.output_format == want_fmt
        ):
            return True
        self._stop_decoder()
        decoder = H264Decoder(
            width,
            height,
            on_frame=self._on_decoded_frame,
            on_status=self._status,
            on_need_keyframe=self.request_keyframe,
            output_format=want_fmt,
        )
        if not decoder.start():
            self.last_error = decoder.last_error
            return False
        self._decoder = decoder
        self._decoder_size = (width, height)
        # Fresh decoder has no reference picture: ask for an IDR immediately.
        self.request_keyframe()
        return True

    def _on_decoded_frame(self, raw: bytes, width: int, height: int) -> None:
        self.frames_received += 1
        self._tick_fps()
        dec = self._decoder
        if dec is not None and dec.avg_decode_ms > 0.0:
            self.measured_decode_ms = dec.avg_decode_ms
        # Prefer NV12 zero-conversion fast path when subscribed.
        if self.on_nv12_frame is not None:
            try:
                self.on_nv12_frame(raw, width, height)
            except Exception:
                pass
            return
        # Otherwise hand BGR24 straight on (skips PIL round trip).
        if self.on_raw_frame:
            try:
                self.on_raw_frame(raw, width, height)
            except Exception:
                pass
            return
        try:
            # Raw BGR bytes from ffmpeg, reinterpreted without a channel swap.
            frame = Image.frombytes("RGB", (width, height), raw, "raw", "BGR")
        except Exception:
            return
        if self.on_frame:
            self.on_frame(frame)

    def _stop_decoder(self) -> None:
        decoder = self._decoder
        self._decoder = None
        self._decoder_size = (0, 0)
        if decoder is not None:
            decoder.stop()

    def _tick_fps(self) -> None:
        self._fps_window += 1
        now = time.monotonic()
        elapsed = now - self._fps_t0
        if elapsed >= 1.0:
            self.measured_fps = self._fps_window / elapsed
            self._fps_window = 0
            self._fps_t0 = now

    def _tick_bytes(self, nbytes: int) -> None:
        self._bytes_window += nbytes
        now = time.monotonic()
        elapsed = now - self._bytes_t0
        if elapsed >= 1.0:
            self.measured_bitrate_mbps = (self._bytes_window * 8.0) / (elapsed * 1_000_000.0)
            self._bytes_window = 0
            self._bytes_t0 = now

    def disconnect(self) -> None:
        self._generation += 1
        self._running = False
        self._streaming = False
        self._stop_decoder()
        sock = self._sock
        self._sock = None
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        t = self._thread
        self._thread = None
        if t and t.is_alive() and t is not threading.current_thread():
            # Closing the socket should unblock read(); join long enough for that.
            t.join(timeout=3.0)
        self.connected = False
        self.streaming = False
        self.measured_fps = 0.0
        self.measured_rtt_ms = 0.0
        self.measured_bitrate_mbps = 0.0
        self.measured_decode_ms = 0.0
        self._reader.reset()

    def _status(self, message: str) -> None:
        if self.on_status:
            try:
                self.on_status(message)
            except Exception:
                pass
