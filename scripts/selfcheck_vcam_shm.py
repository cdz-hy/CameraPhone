"""Virtual-camera shared memory check.

Regression test for the ctypes signature bug that made start() always fail with
"创建共享内存失败": CreateFileMappingW/MapViewOfFile were called without
argtypes/restype, so INVALID_HANDLE_VALUE overflowed and the mapped pointer was
truncated to 32 bits.

Reads the mapping back through an independent handle, which is what another
process (OBS, 腾讯会议) does.
"""
import mmap
import os
import struct
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))

from PIL import Image

from camphone_desktop.native_vcam import (
    HEADER_SIZE,
    MAGIC,
    MAX_PIXELS,
    MMF_NAME,
    NativeVirtualCamera,
    find_dll,
)

W, H = 1280, 720
MAP_SIZE = HEADER_SIZE + MAX_PIXELS


def check_stable_dll_path() -> None:
    """
    The filter must be registered from a path that survives the process.

    A frozen build unpacks to %TEMP%\\_MEIxxxxxx, which is deleted on exit; a
    registration pointing there leaves OBS with a dead camera.
    """
    saved = getattr(sys, "frozen", None)
    sys.frozen = True
    try:
        dll = find_dll()
    finally:
        if saved is None:
            del sys.frozen
        else:
            sys.frozen = saved

    assert dll is not None, "find_dll() found no DLL"
    expected = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CameraPhone"
    print(f"frozen 模式解析到 DLL: {dll}")
    assert expected in dll.parents, f"DLL not persisted to {expected}: {dll}"
    assert dll.exists(), f"resolved DLL missing: {dll}"
    print("DLL 落在持久目录（退出后仍然存在）")


def check_aspect_preserved() -> None:
    """
    The published size must keep the source aspect ratio.

    Clamping each axis independently turned a portrait 1080x1920 stream into
    1080x1080 -- a literal square -- and never matched the incoming frames, so
    the camera was restarted on every preview tick.
    """
    vcam = NativeVirtualCamera()
    vcam.registered = True
    for req in ((1280, 720), (720, 1280), (1920, 1080), (1080, 1920), (640, 480), (2560, 1440)):
        assert vcam.start(req[0], req[1], 30), f"start{req} failed: {vcam.last_error!r}"
        got = vcam.size
        vcam.stop()
        src_ar = req[0] / req[1]
        out_ar = got[0] / got[1]
        print(f"  {req[0]}x{req[1]} -> {got[0]}x{got[1]}  (AR {src_ar:.3f} -> {out_ar:.3f})")
        assert abs(src_ar - out_ar) < 0.01, f"aspect changed for {req}: {got}"
        assert got[0] * got[1] <= MAX_PIXELS // 3, f"over mapping budget: {got}"


def check_send_bgr_fast_path() -> None:
    """Raw BGR must reach memory untouched -- this path skips the PIL round trip."""
    vcam = NativeVirtualCamera()
    vcam.registered = True
    assert vcam.start(W, H, 30), f"start() failed: {vcam.last_error!r}"
    try:
        # Byte pattern where position and value both vary, so a stride or row
        # order mistake cannot pass by accident.
        raw = bytes(((i * 7 + (i // 3) * 13) & 0xFF) for i in range(W * H * 3))
        assert vcam.send_bgr(raw, W, H), "send_bgr rejected a matching size"
        with mmap.mmap(-1, MAP_SIZE, tagname=MMF_NAME) as view:
            magic, width, height, stride = struct.unpack_from("<IIII", view, 0)
            assert magic == MAGIC, f"bad magic {magic:#x}"
            assert (width, height, stride) == (W, H, W * 3), f"bad header {(width, height, stride)}"
            got = view[HEADER_SIZE:HEADER_SIZE + len(raw)]
            assert got == raw, "fast path altered the pixels"
        # A frame that needs scaling must be refused, not silently truncated.
        assert not vcam.send_bgr(raw, W + 2, H), "send_bgr accepted a mismatched size"
        print(f"send_bgr 直通 {len(raw)} 字节逐字节一致，尺寸不符时正确拒绝")
    finally:
        vcam.stop()


def main() -> None:
    check_stable_dll_path()
    check_aspect_preserved()
    check_send_bgr_fast_path()
    vcam = NativeVirtualCamera()
    vcam.registered = True  # DLL registration is unrelated to the mapping itself

    assert vcam.start(W, H, 30), f"start() failed: {vcam.last_error!r}"
    print(f"start() ok  size={vcam.size}")

    # A frame we can recognise: solid red.
    vcam.send(Image.new("RGB", (W, H), (255, 0, 0)))

    with mmap.mmap(-1, MAP_SIZE, tagname=MMF_NAME) as view:
        magic, width, height, stride = struct.unpack_from("<IIII", view, 0)
        print(f"独立句柄读到 magic={magic:#x} {width}x{height} stride={stride}")
        assert magic == MAGIC, f"bad magic {magic:#x}, expected {MAGIC:#x}"
        assert (width, height) == (W, H), f"bad size {(width, height)}"
        assert stride == W * 3, f"bad stride {stride}"

        b, g, r = view[HEADER_SIZE : HEADER_SIZE + 3]
        print(f"首像素 RGB=({r},{g},{b})  (期望 (255,0,0))")
        assert (r, g, b) == (255, 0, 0), "frame pixels not written to shared memory"

    vcam.stop()
    with mmap.mmap(-1, MAP_SIZE, tagname=MMF_NAME) as view:
        assert struct.unpack_from("<I", view, 0)[0] == 0, "magic not cleared on stop"
    print("stop() 已清 magic（滤镜回落占位图）")

    assert vcam.start(W, H, 30), f"restart failed: {vcam.last_error!r}"
    assert vcam.size == (W, H)
    vcam.stop()
    print("\n✅ 虚拟摄像头共享内存通路验证通过")


if __name__ == "__main__":
    main()
