"""Integration test: mock phone server + desktop receiver."""
from __future__ import annotations

import socket
import struct
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1] / "desktop"
sys.path.insert(0, str(ROOT))

from camphone_desktop.receiver import StreamReceiver  # noqa: E402
from camphone_desktop import protocol  # noqa: E402


MAGIC = b"CPHS"


def pack(msg_type: int, payload: bytes) -> bytes:
    return MAGIC + struct.pack(">BI", msg_type, len(payload)) + payload


def send_json(sock: socket.socket, msg_type: int, data: dict) -> None:
    sock.sendall(pack(msg_type, __import__("json").dumps(data).encode("utf-8")))


def read_msg(sock: socket.socket) -> tuple[int, bytes]:
    header = b""
    while len(header) < 9:
        chunk = sock.recv(9 - len(header))
        if not chunk:
            raise ConnectionError("closed")
        header += chunk
    msg_type, length = struct.unpack(">BI", header[4:9])
    payload = b""
    while len(payload) < length:
        chunk = sock.recv(length - len(payload))
        if not chunk:
            raise ConnectionError("closed")
        payload += chunk
    return msg_type, payload


def make_jpeg(index: int, w: int, h: int) -> bytes:
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[:] = (40, 50, 60)
    cv2.putText(img, f"TEST {index}", (30, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (200, 220, 210), 2)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
    assert ok
    return buf.tobytes()


def run_server(
    port: int, ready: threading.Event, frames_sent: list, stop: threading.Event
) -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(1)
    ready.set()
    conn, _ = server.accept()
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    state = {"streaming": False, "w": 640, "h": 480, "fps": 30}

    def reader():
        # A closed connection is how this thread ends. Letting the exception
        # escape would print a traceback from a daemon thread, which races
        # interpreter shutdown and fails the whole process with a bogus
        # non-zero exit -- the test would report a failure it never had.
        try:
            while True:
                msg_type, payload = read_msg(conn)
                if msg_type == protocol.TYPE_HELLO:
                    send_json(
                        conn,
                        protocol.TYPE_HELLO_ACK,
                        {"version": 1, "device": "TestPhone", "cameras": []},
                    )
                elif msg_type == protocol.TYPE_START_STREAM:
                    import json

                    data = json.loads(payload.decode("utf-8"))
                    state.update(
                        w=int(data["width"]),
                        h=int(data["height"]),
                        fps=int(data["fps"]),
                        streaming=True,
                    )
                    send_json(
                        conn,
                        protocol.TYPE_STREAM_STATUS,
                        {"ok": True, "width": state["w"], "height": state["h"], "fps": state["fps"], "codec": "MJPEG"},
                    )
                elif msg_type == protocol.TYPE_STOP_STREAM:
                    state["streaming"] = False
                elif msg_type == protocol.TYPE_PING:
                    conn.sendall(pack(protocol.TYPE_PONG, payload))
        except Exception:
            pass

    def writer():
        idx = 0
        try:
            while True:
                time.sleep(1 / 30)
                if not state["streaming"]:
                    continue
                idx += 1
                jpeg = make_jpeg(idx, state["w"], state["h"])
                payload = (
                    struct.pack(">QHH", int(time.time() * 1e6), state["w"], state["h"])
                    + bytes([protocol.CODEC_MJPEG])
                    + jpeg
                )
                conn.sendall(pack(protocol.TYPE_VIDEO_FRAME, payload))
                frames_sent.append(idx)
        except Exception:
            pass

    threads = [
        threading.Thread(target=reader, daemon=True),
        threading.Thread(target=writer, daemon=True),
    ]
    for t in threads:
        t.start()
    # Clean up before returning: a thread still running when the interpreter
    # finalizes aborts the process, turning a pass into a non-zero exit.
    stop.wait(3)
    conn.close()
    for t in threads:
        t.join(2)
    server.close()


def main() -> int:
    port = 18999
    ready = threading.Event()
    stop = threading.Event()
    frames_sent: list = []
    server = threading.Thread(
        target=run_server, args=(port, ready, frames_sent, stop), daemon=True
    )
    server.start()
    ready.wait(2)

    frames = []
    done = threading.Event()

    def on_frame(frame):
        frames.append(frame.size)
        if len(frames) >= 5:
            done.set()

    rx = StreamReceiver()
    rx.on_frame = on_frame
    rx.on_status = lambda m: print("status:", m)
    rx.connect("127.0.0.1", port, width=640, height=480, fps=30, jpeg_quality=70)
    ok = done.wait(5)
    print(f"frames={len(frames)} shapes={frames[:3]} connected={rx.connected} streaming={rx.streaming}")
    rx.send_stop()
    rx.disconnect()
    stop.set()
    server.join(4)
    if ok and frames:
        print("integration self-check OK")
        return 0
    print("integration self-check FAILED")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
