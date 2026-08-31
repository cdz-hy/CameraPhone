"""Desktop picture rotation/mirror check.

Exercises the transform helpers directly on a stub, so no window is needed. The
pixel mapping is asserted against an independent formula rather than against
PIL's own output, which would only prove the test agrees with itself.
"""
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))

from PIL import Image

from camphone_desktop.app import App

W, H = 4, 2


def stub(rotation: str, mirror: bool = False):
    """An App instance with only the attributes the transform helpers read.

    Bypasses __init__ so no window or Tk interpreter is created.
    """
    obj = App.__new__(App)
    obj._rotation = rotation
    obj._mirror = mirror
    return obj


def source() -> Image.Image:
    """A 4x2 image where every pixel is uniquely identifiable."""
    img = Image.new("RGB", (W, H))
    for y in range(H):
        for x in range(W):
            img.putpixel((x, y), (x * 10, y * 10, 0))
    return img


def check_rotation() -> None:
    # Clockwise quadrant mapping: source (sx,sy) -> destination (H-1-sy, sx).
    for rotation, (ow, oh) in (("90", (H, W)), ("180", (W, H)), ("270", (H, W)), ("0", (W, H))):
        out = App._apply_transform(stub(rotation), source())
        assert out.size == (ow, oh), f"{rotation}° gave size {out.size}, expected {(ow, oh)}"
        for sy in range(H):
            for sx in range(W):
                want = (sx * 10, sy * 10, 0)
                if rotation == "90":
                    dx, dy = H - 1 - sy, sx
                elif rotation == "180":
                    dx, dy = W - 1 - sx, H - 1 - sy
                elif rotation == "270":
                    dx, dy = sy, W - 1 - sx
                else:
                    dx, dy = sx, sy
                got = out.getpixel((dx, dy))
                assert got == want, (
                    f"{rotation}°: source{(sx, sy)} should land at {(dx, dy)}, found {got} not {want}"
                )
        print(f"  {rotation:>3}° -> {out.size[0]}x{out.size[1]}  像素映射正确")


def check_mirror() -> None:
    out = App._apply_transform(stub("0", mirror=True), source())
    assert out.size == (W, H), f"mirror changed the size: {out.size}"
    for sy in range(H):
        for sx in range(W):
            assert out.getpixel((W - 1 - sx, sy)) == (sx * 10, sy * 10, 0), "mirror mapping wrong"
    print(f"  水平镜像 -> {out.size[0]}x{out.size[1]}  像素映射正确")


def check_combined_and_sizes() -> None:
    # Mirror after rotation must still be a pure horizontal flip of the result.
    a = App._apply_transform(stub("90", mirror=True), source())
    b = App._apply_transform(stub("90"), source()).transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    assert a.tobytes() == b.tobytes(), "mirror must apply after rotation"
    print("  旋转+镜像 顺序正确")

    for rotation, expect in (("0", (W, H)), ("90", (H, W)), ("180", (W, H)), ("270", (H, W))):
        got = App._rotated_size(stub(rotation), W, H)
        assert got == expect, f"_rotated_size({rotation}) = {got}, expected {expect}"
    print("  90/270 交换宽高，0/180 不交换")


def check_rotation_choices() -> None:
    """Every button value must be a plain angle the transform understands.

    There is deliberately no "follow the phone" mode: the phone already emits an
    upright picture (CameraX target rotation for H.264, rotateNv21InPlace for
    MJPEG), so tracking its rotation could only rotate the image a second time.
    """
    from camphone_desktop.app import ROTATION_CHOICES

    assert len(ROTATION_CHOICES) == 4, f"unexpected rotation choices: {ROTATION_CHOICES}"
    s = stub("0")
    s._refresh_transform = lambda: None
    for value in ROTATION_CHOICES:
        # Raises if a non-numeric label such as "自动" ever comes back.
        assert App._rotation_degrees(stub(value)) == int(value)
        App._on_rotation_changed(s, value)
        assert s._rotation == value, f"{value} was rewritten to {s._rotation!r}"
    print("  旋转选项均为可直接落盘的角度值（无「自动」死开关）")


def check_legacy_auto_migrates() -> None:
    """A settings file written by the build that had "auto" must degrade safely."""
    import json
    import tempfile

    from camphone_desktop import settings as S

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "settings.json"
        path.write_text(
            json.dumps({"view_rotation": "auto", "fps": 24, "width": 1920}),
            encoding="utf-8",
        )
        original = S.settings_path
        S.settings_path = lambda: path
        try:
            loaded = S.load_settings()
        finally:
            S.settings_path = original
        assert loaded.view_rotation == "0", f"legacy auto survived as {loaded.view_rotation!r}"
        assert (loaded.fps, loaded.width) == (24, 1920), "migration clobbered other fields"

    # The reader is defensive too, for a settings object built by hand.
    assert App._rotation_degrees(stub("auto")) == 0
    print("  旧版 \"auto\" 设置回退为 0°，且不影响其他字段")


def check_publish_resyncs_on_mismatch() -> None:
    """A transformed frame the camera cannot fit must resync it, not squash it.

    vcam.send() scales a size mismatch with BILINEAR; if the transform path
    never asks for a resync, that squash is permanent and reads as blur.
    """
    bgr = bytes(W * H * 3)
    sent: list[tuple[int, int]] = []
    vcam = SimpleNamespace(
        enabled=True, size=(W, H), send=lambda img: sent.append(img.size)
    )
    s = stub("90")
    s.ui_queue = queue.Queue()
    s.vcam = vcam
    App._publish_raw(s, bgr, W, H)
    # 4x2 rotated 90° is 2x4; a camera still publishing 4x2 must be asked to move.
    assert ("resync_vcam", (H, W)) in list(s.ui_queue.queue), "mismatch did not request a resync"
    assert sent == [(H, W)], f"transformed frame was not sent: {sent}"

    # Matching camera: the frame flows and no resync event is posted.
    s.ui_queue = queue.Queue()
    vcam.size = (H, W)
    App._publish_raw(s, bgr, W, H)
    assert s.ui_queue.empty(), "a matching size should not resync"
    assert sent == [(H, W), (H, W)], f"second frame not sent: {sent}"

    # No transform + matching camera stays on the BGR fast path.
    fast: list[bool] = []
    slow: list = []
    s2 = stub("0")
    s2.ui_queue = queue.Queue()
    s2.vcam = SimpleNamespace(
        enabled=True, size=(W, H),
        send_bgr=lambda *a: fast.append(True) or True,
        send=lambda img: slow.append(img),
    )
    App._publish_raw(s2, bgr, W, H)
    assert fast and not slow, "a no-transform frame must go through send_bgr, not PIL"
    assert s2.ui_queue.empty()

    # The MJPEG path shares the helper, so it heals the same way.
    vcam.size = (W, H)
    img = Image.new("RGB", (W, H))
    s3 = stub("90")
    s3.ui_queue = queue.Queue()
    s3.vcam = vcam
    App._on_frame(s3, img)
    assert ("resync_vcam", (H, W)) in list(s3.ui_queue.queue), "MJPEG path did not resync"
    assert s3._pending_preview is img
    print("  尺寸失配时请求重发布（旋转与镜像共用），无变换走 BGR 直通")


def check_transform_active() -> None:
    cases = [
        (("0", False), False),
        (("0", True), True),
        (("180", False), True),
        # A legacy "auto" value must not accidentally switch on the PIL path.
        (("auto", False), False),
    ]
    for (rot, mir), expect in cases:
        got = App._transform_active(stub(rot, mirror=mir))
        assert got == expect, f"transform_active({rot}, mirror={mir}) = {got}"
    # The fast path must only be taken when nothing is applied -- it skips the
    # PIL round trip, so using it with a transform would silently drop the flip.
    s = stub("90")
    assert App._transform_active(s) is True
    print("  无变换时才走 BGR 直通快路径")


def publisher_stub(run: bool = True):
    """An App with only what _on_raw_frame / _publish_loop touch."""
    obj = App.__new__(App)
    obj._latest_raw = None
    obj._published_raw = None
    obj._raw_ready = threading.Event()
    obj._pending_preview = None
    obj._last_frame_ts = 0.0
    obj.preview_running = run
    obj.ui_queue = queue.Queue()
    return obj


def check_raw_frame_hands_off() -> None:
    """The decoder's reader thread must hand the frame over, never publish it.

    Publishing inline stalled ffmpeg's stdout whenever the virtual camera was
    slow. ffmpeg then stopped draining its stdin, the access-unit queue hit its
    cap, and feed() threw the whole backlog away to wait for an IDR -- the
    freeze the status bar reports as "H.264 解码落后于网络".
    """
    obj = publisher_stub()
    published: list = []
    obj._publish_raw = lambda *a: published.append(a)

    t0 = time.perf_counter()
    for _ in range(200):
        App._on_raw_frame(obj, b"", 4, 2)
    elapsed = time.perf_counter() - t0

    assert not published, "the decoder thread published inline instead of handing off"
    assert obj._raw_ready.is_set(), "the handoff did not wake the publisher"
    assert obj._latest_raw == (b"", 4, 2), f"unexpected handoff: {obj._latest_raw}"
    print(f"  解码线程只交接不发布：200 帧耗时 {elapsed * 1000:.2f} ms")


def check_publisher_skips_to_newest() -> None:
    """A camera that cannot keep up must cost frames, never accumulate latency."""
    obj = publisher_stub()
    received: list = []
    release = threading.Event()

    def slow_publish(bgr, w, h):
        release.wait(0.5)  # stands in for a camera slower than the stream
        received.append(bgr)

    obj._publish_raw = slow_publish
    thread = threading.Thread(target=App._publish_loop, args=(obj,), daemon=True)
    thread.start()
    try:
        for i in range(10):
            App._on_raw_frame(obj, bytes([i]), 1, 1)
            time.sleep(0.01)
        release.set()
        time.sleep(0.15)
    finally:
        obj.preview_running = False
        obj._raw_ready.set()
        thread.join(1.0)

    assert received, "the publisher never published"
    assert len(received) < 10, f"the publisher queued instead of skipping: {len(received)}"
    assert received[-1] == bytes([9]), "the publisher did not end on the newest frame"
    print(f"  相机慢时跳到最新帧：喂入 10 帧，只发布 {len(received)} 帧")


def main() -> None:
    check_rotation()
    check_mirror()
    check_combined_and_sizes()
    check_rotation_choices()
    check_legacy_auto_migrates()
    check_publish_resyncs_on_mismatch()
    check_transform_active()
    check_raw_frame_hands_off()
    check_publisher_skips_to_newest()
    print("\n✅ 电脑端旋转/镜像变换验证通过")


if __name__ == "__main__":
    main()
