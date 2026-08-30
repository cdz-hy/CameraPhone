"""Protocol self-check (no network)."""
from __future__ import annotations

import socket
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "desktop"
sys.path.insert(0, str(ROOT))

from camphone_desktop import protocol  # noqa: E402


class _PartialTimeoutSock:
    """Returns a few bytes then times out mid-message, then streams the rest."""

    def __init__(self, data: bytes, chunk: int = 5) -> None:
        self.data = data
        self.pos = 0
        self.chunk = chunk
        self.timeouts_left = 2

    def recv(self, n: int) -> bytes:
        if self.timeouts_left > 0:
            self.timeouts_left -= 1
            take = min(3, len(self.data) - self.pos)
            if take > 0 and self.timeouts_left == 1:
                part = self.data[self.pos : self.pos + take]
                self.pos += take
                return part
            raise socket.timeout()
        take = min(self.chunk, len(self.data) - self.pos, n)
        if take == 0:
            raise socket.timeout()
        part = self.data[self.pos : self.pos + take]
        self.pos += take
        return part


class _SimpleSock:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def recv(self, n: int) -> bytes:
        if self.pos >= len(self.data):
            raise socket.timeout()
        take = min(n, len(self.data) - self.pos)
        part = self.data[self.pos : self.pos + take]
        self.pos += take
        return part


def main() -> int:
    msg = protocol.pack_message(protocol.TYPE_PING, b"12345678")
    assert msg[:4] == b"CPHS"
    assert msg[4] == protocol.TYPE_PING
    assert struct.unpack(">I", msg[5:9])[0] == 8
    assert msg[9:] == b"12345678"

    data = b"\xff\xd8jpegdata\xff\xd9"
    frame = (
        struct.pack(">QHH", 123456, 1280, 720)
        + bytes([protocol.CODEC_MJPEG])
        + data
    )
    header, body = protocol.parse_video_frame(frame)
    assert header.pts_us == 123456
    assert header.width == 1280
    assert header.height == 720
    assert header.codec == protocol.CODEC_MJPEG
    assert body == data

    start = protocol.make_start_stream(1280, 720, 30, jpeg_quality=80)
    assert start[:4] == b"CPHS"
    assert start[4] == protocol.TYPE_START_STREAM

    bitrate = protocol.estimate_bitrate_kbps(1280, 720, 30, 80)
    assert bitrate > 100

    # SocketReader must keep partial bytes across mid-message timeouts.
    payload = b"\xff\xd8jpeg\xff\xd9" * 3
    wire = protocol.pack_message(
        protocol.TYPE_VIDEO_FRAME,
        struct.pack(">QHH", 1, 640, 480) + bytes([protocol.CODEC_MJPEG]) + payload,
    )
    reader = protocol.SocketReader()
    sock = _PartialTimeoutSock(wire, chunk=5)
    try:
        reader.read_message(sock)
        raise AssertionError("expected timeout on first partial read")
    except socket.timeout:
        assert len(reader._buf) > 0
    msg2 = reader.read_message(sock)
    assert msg2.type == protocol.TYPE_VIDEO_FRAME
    h2, d2 = protocol.parse_video_frame(msg2.payload)
    assert h2.width == 640 and d2 == payload

    try:
        protocol.SocketReader().read_message(_SimpleSock(b"XXXX" + b"\x00" * 20))
        raise AssertionError("expected ProtocolError")
    except protocol.ProtocolError:
        pass

    print("protocol self-check OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
