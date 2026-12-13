"""CameraPhone protocol implementation (CPP/1.0)."""
from __future__ import annotations

import json
import socket
import struct
from dataclasses import dataclass
from typing import Any, Optional

MAGIC = b"CPHS"
VERSION = 1

TYPE_HELLO = 0x01
TYPE_HELLO_ACK = 0x02
TYPE_START_STREAM = 0x10
TYPE_STOP_STREAM = 0x11
TYPE_STREAM_STATUS = 0x12
# Client -> phone: emit an IDR now. Sent when the decoder had to skip units and
# needs a clean reference instead of waiting out the GOP.
TYPE_REQUEST_KEYFRAME = 0x13
TYPE_VIDEO_FRAME = 0x20
TYPE_PING = 0x30
TYPE_PONG = 0x31
TYPE_ERROR = 0x40
TYPE_LOG = 0x50
TYPE_SETTINGS = 0x60

CODEC_MJPEG = 0x00
CODEC_H264 = 0x01

MAX_PAYLOAD = 16 * 1024 * 1024
MAX_CONTROL_PAYLOAD = 1024 * 1024

HEADER_SIZE = 9
HEARTBEAT_INTERVAL_S = 3.0
IDLE_TIMEOUT_S = 10.0


class ProtocolError(Exception):
    pass


@dataclass
class Message:
    type: int
    payload: bytes


def pack_message(msg_type: int, payload: bytes) -> bytes:
    return MAGIC + struct.pack(">BI", msg_type & 0xFF, len(payload)) + payload


def pack_json(msg_type: int, data: dict[str, Any]) -> bytes:
    return pack_message(msg_type, json.dumps(data, ensure_ascii=False).encode("utf-8"))


class SocketReader:
    """Buffered exact-length reader that survives mid-message socket timeouts."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def reset(self) -> None:
        self._buf.clear()

    def recv_exact(self, sock: socket.socket, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("socket closed")
            self._buf.extend(chunk)
        data = bytes(self._buf[:n])
        del self._buf[:n]
        return data

    def read_message(self, sock: socket.socket) -> Message:
        header = self.recv_exact(sock, HEADER_SIZE)
        if header[:4] != MAGIC:
            raise ProtocolError("invalid magic")
        msg_type, length = struct.unpack(">BI", header[4:9])
        limit = MAX_PAYLOAD if msg_type == TYPE_VIDEO_FRAME else MAX_CONTROL_PAYLOAD
        if length < 0 or length > limit:
            raise ProtocolError(f"invalid payload length: {length}")
        payload = self.recv_exact(sock, length) if length else b""
        return Message(type=msg_type, payload=payload)


# Module-level helpers kept for simple one-shot use (handshake).
# Long-lived connections should use SocketReader so partial reads survive timeouts.
_default_reader = SocketReader()


def recv_exact(sock: socket.socket, n: int) -> bytes:
    return _default_reader.recv_exact(sock, n)


def read_message(sock: socket.socket) -> Message:
    return _default_reader.read_message(sock)


def reset_reader() -> None:
    _default_reader.reset()


def send_message(sock: socket.socket, msg_type: int, payload: bytes = b"") -> None:
    sock.sendall(pack_message(msg_type, payload))


def send_json(sock: socket.socket, msg_type: int, data: dict[str, Any]) -> None:
    sock.sendall(pack_json(msg_type, data))


def parse_hello(payload: bytes) -> dict[str, Any]:
    return json.loads(payload.decode("utf-8"))


def make_start_stream(
    width: int,
    height: int,
    fps: int,
    camera: str = "BACK",
    codec: str = "MJPEG",
    jpeg_quality: int = 80,
    bitrate_kbps: int = 4000,
    flash: bool = False,
    mirror: bool = False,
) -> bytes:
    data = {
        "width": width,
        "height": height,
        "fps": fps,
        "camera": camera,
        "codec": codec,
        "jpeg_quality": jpeg_quality,
        "bitrate_kbps": bitrate_kbps,
        "flash": flash,
        "mirror": mirror,
    }
    return pack_json(TYPE_START_STREAM, data)


@dataclass
class VideoFrameHeader:
    pts_us: int
    width: int
    height: int
    codec: int


def parse_video_frame(payload: bytes) -> tuple[VideoFrameHeader, bytes]:
    if len(payload) < 13:
        raise ProtocolError("video frame too short")
    pts_us, width, height = struct.unpack(">QHH", payload[:12])
    codec = payload[12]
    data = payload[13:]
    return VideoFrameHeader(pts_us=pts_us, width=width, height=height, codec=codec), data


def estimate_bitrate_kbps(width: int, height: int, fps: int, quality: int) -> int:
    q = max(30, min(95, quality)) / 100.0
    bpp = 0.04 + q * 0.20
    return int(max(200, min(40000, (width * height * fps * bpp) / 1000.0)))
