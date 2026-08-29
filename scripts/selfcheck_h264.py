"""End-to-end check of the H.264 path: fake phone -> StreamReceiver -> PIL frames."""
import json
import socket
import struct
import subprocess
import sys
import threading
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(
    0, str(__import__("pathlib").Path(__file__).resolve().parent.parent / "desktop")
)

from camphone_desktop import protocol
from camphone_desktop.h264_decoder import find_ffmpeg
from camphone_desktop.receiver import StreamReceiver

W, H, FPS = 1280, 720, 30
PORT = 18899


def make_stream(seconds: float = 2.0) -> bytes:
    ff = find_ffmpeg()
    assert ff, "no ffmpeg found"
    cmd = [
        ff, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc=size={W}x{H}:rate={FPS}:duration={seconds}",
        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
        "-tune", "zerolatency", "-profile:v", "baseline",
        "-x264-params", "repeat-headers=1", "-b:v", "4000k", "-f", "h264", "pipe:1",
    ]
    data = subprocess.run(cmd, capture_output=True).stdout
    assert data, "ffmpeg produced no stream"
    return data


def serve(stream: bytes, ready: threading.Event):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", PORT))
    srv.listen(1)
    ready.set()
    conn, _ = srv.accept()
    conn.settimeout(10.0)

    def send(payload: bytes):
        conn.sendall(payload)

    # HELLO -> HELLO_ACK
    msg = protocol.read_message(conn)
    assert msg.type == protocol.TYPE_HELLO, f"expected HELLO, got {msg.type:#x}"
    send(protocol.pack_json(protocol.TYPE_HELLO_ACK, {
        "version": 1, "device": "FakePhone",
        "cameras": [{"id": "BACK", "label": "后置"}],
    }))
    # START_STREAM -> STREAM_STATUS(ok, codec=H264)
    msg = protocol.read_message(conn)
    assert msg.type == protocol.TYPE_START_STREAM
    req = json.loads(msg.payload.decode())
    print(f"  手机收到 START_STREAM: codec={req.get('codec')} "
          f"{req.get('width')}x{req.get('height')}@{req.get('fps')} "
          f"{req.get('bitrate_kbps')}kbps")
    send(protocol.pack_json(protocol.TYPE_STREAM_STATUS, {
        "ok": True, "width": W, "height": H, "fps": FPS, "codec": "H264",
    }))

    # Split into per-frame-ish chunks so the decoder sees an incremental stream.
    chunks = [stream[i:i + 8000] for i in range(0, len(stream), 8000)]
    pts = 0
    for index, chunk in enumerate(chunks):
        if index == 1:
            # Mirrors the phone: the first status echoes the requested size, then
            # the real (possibly transposed) one arrives once the camera resolves.
            send(protocol.pack_json(protocol.TYPE_STREAM_STATUS, {
                "ok": True, "width": H, "height": W, "fps": FPS, "codec": "H264",
            }))
            time.sleep(0.05)
            send(protocol.pack_json(protocol.TYPE_STREAM_STATUS, {
                "ok": True, "width": W, "height": H, "fps": FPS, "codec": "H264",
            }))
        # Same layout parse_video_frame expects: >QHH + codec byte + data
        body = struct.pack(">QHH", pts, W, H) + bytes([protocol.CODEC_H264]) + chunk
        send(protocol.pack_message(protocol.TYPE_VIDEO_FRAME, body))
        pts += 1_000_000 // FPS
        time.sleep(1.0 / FPS)
    time.sleep(1.0)
    conn.close()
    srv.close()


def main():
    stream = make_stream(2.0)
    print(f"H.264 测试码流: {len(stream)} bytes ({len(stream)*8/2/1e6:.2f} Mbps)")

    ready = threading.Event()
    threading.Thread(target=serve, args=(stream, ready), daemon=True).start()
    ready.wait(5)

    frames = []
    lock = threading.Lock()

    def on_frame(img):
        with lock:
            frames.append(img)

    statuses = []
    rx = StreamReceiver()
    rx.on_frame = on_frame
    rx.on_status = lambda s: statuses.append(s)

    rx.connect(host="127.0.0.1", port=PORT, width=W, height=H, fps=FPS,
               codec="H264", bitrate_kbps=4000, timeout=5.0)
    print(f"  connect() 返回; active_codec={rx.active_codec} "
          f"stream={rx.stream_width}x{rx.stream_height}")

    deadline = time.time() + 8
    while time.time() < deadline and len(frames) < 30:
        time.sleep(0.1)

    with lock:
        got = list(frames)
    corrected = [s for s in statuses if "分辨率修正" in s]
    size_after = (rx.stream_width, rx.stream_height)
    rx.disconnect()

    print(f"\n解码得到 {len(got)} 帧")
    print(f"  尺寸修正回调: {corrected or '（无）'}")
    print(f"  修正后 stream size: {size_after[0]}x{size_after[1]}")
    assert size_after == (W, H), f"size correction not applied: {size_after}"
    assert corrected, "phone never reported the corrected resolution"
    if got:
        f0 = got[0]
        print(f"  首帧: {f0.size} mode={f0.mode}")
        # A correct decode is not a flat image.
        extrema = f0.convert("L").getextrema()
        print(f"  亮度范围: {extrema}  (纯色会是 (0,0) 或 (255,255))")
        assert extrema[1] > extrema[0], "decoded frame looks blank"
        print("\n✅ H.264 通路验证通过")
    else:
        print("\n❌ 没有解码出任何帧")
        for s in statuses[-8:]:
            print("   status:", s)
        sys.exit(1)


if __name__ == "__main__":
    main()
