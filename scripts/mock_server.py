"""Mock Android stream server for desktop integration testing."""
from __future__ import annotations

import json
import socket
import struct
import threading
import time

import cv2
import numpy as np


MAGIC = b"CPHS"


def pack(msg_type: int, payload: bytes) -> bytes:
    return MAGIC + struct.pack(">BI", msg_type, len(payload)) + payload


def send_json(sock: socket.socket, msg_type: int, data: dict) -> None:
    sock.sendall(pack(msg_type, json.dumps(data).encode("utf-8")))


def read_msg(sock: socket.socket) -> tuple[int, bytes]:
    header = b""
    while len(header) < 9:
        chunk = sock.recv(9 - len(header))
        if not chunk:
            raise ConnectionError("closed")
        header += chunk
    if header[:4] != MAGIC:
        raise RuntimeError("bad magic")
    msg_type, length = struct.unpack(">BI", header[4:9])
    payload = b""
    while len(payload) < length:
        chunk = sock.recv(length - len(payload))
        if not chunk:
            raise ConnectionError("closed")
        payload += chunk
    return msg_type, payload


def make_frame(index: int, width: int, height: int) -> bytes:
    img = np.zeros((height, width, 3), dtype=np.uint8)
    img[:] = (32, 40, 48)
    cv2.putText(
        img,
        f"CameraPhone Mock {index}",
        (40, height // 2),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.2,
        (200, 230, 220),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        img,
        time.strftime("%H:%M:%S"),
        (40, height // 2 + 48),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.9,
        (120, 200, 180),
        2,
        cv2.LINE_AA,
    )
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        return b""
    return buf.tobytes()


def handle_client(conn: socket.socket, addr) -> None:
    print(f"client connected: {addr}")
    streaming = False
    width, height, fps = 640, 480, 30
    try:
        while True:
            msg_type, payload = read_msg(conn)
            if msg_type == 0x01:  # HELLO
                send_json(
                    conn,
                    0x02,
                    {
                        "version": 1,
                        "device": "MockPhone",
                        "cameras": [
                            {"id": "BACK", "label": "后置"},
                            {"id": "FRONT", "label": "前置"},
                        ],
                    },
                )
            elif msg_type == 0x10:  # START
                data = json.loads(payload.decode("utf-8"))
                width = int(data.get("width", 640))
                height = int(data.get("height", 480))
                fps = max(1, min(60, int(data.get("fps", 30))))
                streaming = True
                send_json(
                    conn,
                    0x12,
                    {"ok": True, "width": width, "height": height, "fps": fps, "codec": "MJPEG"},
                )
                print(f"stream start {width}x{height}@{fps}")
            elif msg_type == 0x11:
                streaming = False
                send_json(conn, 0x12, {"ok": True, "stopped": True})
            elif msg_type == 0x30:
                conn.sendall(pack(0x31, payload))

            if streaming:
                # Send a burst of frames after each control message using a side thread instead.
                pass
    except Exception as exc:  # noqa: BLE001
        print(f"client end: {exc}")
    finally:
        try:
            conn.close()
        except OSError:
            pass


def stream_loop_getter():
    # placeholder
    pass


def main() -> None:
    host = "127.0.0.1"
    port = 8888
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((host, port))
    server.listen(1)
    print(f"mock server listening on {host}:{port}")

    # Simple single client design with frame pusher
    while True:
        conn, addr = server.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        state = {"streaming": False, "w": 640, "h": 480, "fps": 30}

        def reader(c=conn, st=state):
            try:
                while True:
                    msg_type, payload = read_msg(c)
                    if msg_type == 0x01:
                        send_json(
                            c,
                            0x02,
                            {
                                "version": 1,
                                "device": "MockPhone",
                                "cameras": [
                                    {"id": "BACK", "label": "Back"},
                                    {"id": "FRONT", "label": "Front"},
                                ],
                            },
                        )
                    elif msg_type == 0x10:
                        data = json.loads(payload.decode("utf-8"))
                        st["w"] = int(data.get("width", 640))
                        st["h"] = int(data.get("height", 480))
                        st["fps"] = max(1, min(60, int(data.get("fps", 30))))
                        st["streaming"] = True
                        send_json(
                            c,
                            0x12,
                            {
                                "ok": True,
                                "width": st["w"],
                                "height": st["h"],
                                "fps": st["fps"],
                                "codec": "MJPEG",
                            },
                        )
                    elif msg_type == 0x11:
                        st["streaming"] = False
                        send_json(c, 0x12, {"ok": True, "stopped": True})
                    elif msg_type == 0x30:
                        c.sendall(pack(0x31, payload))
            except Exception:
                st["streaming"] = False

        def writer(c=conn, st=state):
            idx = 0
            while True:
                time.sleep(1.0 / max(1, st.get("fps", 30)))
                if not st["streaming"]:
                    continue
                idx += 1
                jpeg = make_frame(idx, st["w"], st["h"])
                if not jpeg:
                    continue
                payload = (
                    struct.pack(">QHH", int(time.time() * 1_000_000), st["w"], st["h"])
                    + bytes([0x00])
                    + jpeg
                )
                try:
                    c.sendall(pack(0x20, payload))
                except Exception:
                    st["streaming"] = False
                    break

        threading.Thread(target=reader, daemon=True).start()
        threading.Thread(target=writer, daemon=True).start()


if __name__ == "__main__":
    main()
