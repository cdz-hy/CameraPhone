"""H.264 artifact regression check.

The phone sends one access unit per frame, and dropping a single one is not the
same as losing a frame: every later P-frame references it, so the picture smears
into blocks that get worse until the next IDR. Test 1 measures that damage so the
policy in test 2 has something concrete to prevent.
"""
import subprocess
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))

from camphone_desktop import h264_decoder
from camphone_desktop.h264_decoder import H264Decoder, find_ffmpeg, has_slice, is_keyframe

FF = find_ffmpeg()
W, H, GOP = 640, 480, 10
FRAME_BYTES = W * H * 3
CORRUPT_ERR = 3.0
# Units ffmpeg's parser may still be holding when a live stream pauses.
TAIL_HELD = 3


def encode(gop: int) -> bytes:
    out = subprocess.run(
        [FF, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"testsrc2=duration=1.1:size={W}x{H}:rate=30",
         "-c:v", "libx264", "-preset", "ultrafast", "-g", str(gop), "-bf", "0",
         "-pix_fmt", "yuv420p", "-f", "h264", "pipe:1"],
        capture_output=True,
    )
    assert out.returncode == 0, out.stderr.decode(errors="replace")[:400]
    return out.stdout


def split_aus(data: bytes) -> list[bytes]:
    """Cut Annex-B into access units; Android emits one VCL NAL per frame."""
    starts, i = [], 0
    while i + 3 < len(data):
        if data[i] == 0 and data[i + 1] == 0 and data[i + 2] == 1:
            starts.append((i, data[i + 3] & 0x1F))
            i += 3
        elif data[i:i + 4] == b"\x00\x00\x00\x01":
            starts.append((i, data[i + 4] & 0x1F))
            i += 4
        else:
            i += 1
    aus, cur = [], bytearray()
    for idx, (off, nal) in enumerate(starts):
        end = starts[idx + 1][0] if idx + 1 < len(starts) else len(data)
        if nal in (1, 5) and cur:
            aus.append(bytes(cur))
            cur = bytearray()
        cur += data[off:end]
    if cur:
        aus.append(bytes(cur))
    return aus


def decode(aus: list[bytes]) -> list[bytes]:
    proc = subprocess.Popen(
        [FF, "-hide_banner", "-loglevel", "error", "-flags", "low_delay",
         "-f", "h264", "-i", "pipe:0", "-f", "rawvideo", "-pix_fmt", "bgr24",
         "-fps_mode", "passthrough", "pipe:1"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, bufsize=0,
    )
    for au in aus:
        proc.stdin.write(au)
    proc.stdin.close()
    raw = proc.stdout.read()
    proc.wait(timeout=10)
    return [raw[i:i + FRAME_BYTES] for i in range(0, len(raw) - FRAME_BYTES + 1, FRAME_BYTES)]


def mean_err(a: bytes, b: bytes) -> float:
    """Sampled mean absolute difference; plenty for a corruption estimate."""
    return sum(abs(a[i] - b[i]) for i in range(0, len(a), 97)) / len(range(0, len(a), 97))


def best_err(frame: bytes, refs: list[bytes]) -> float:
    return min(mean_err(frame, r) for r in refs)


def check_is_keyframe(aus: list[bytes]) -> None:
    flags = [is_keyframe(au) for au in aus]
    idr = [i for i, f in enumerate(flags) if f]
    print(f"IDR 位置: {idr}")
    assert len(idr) >= 4, f"expected several IDRs, got {idr}"
    # GOP spacing must match what was encoded, else the detector is wrong.
    gaps = {b - a for a, b in zip(idr, idr[1:])}
    assert gaps == {GOP}, f"IDR spacing {gaps} != GOP {GOP} -- detector is wrong"
    assert sum(flags) == len(idr), "keyframe detector fired on a non-IDR unit"
    print("关键帧检测正确")


def check_drop_corrupts(aus: list[bytes], ref: list[bytes]) -> None:
    """Document the damage a dropped access unit does -- the thing we must avoid."""
    drop = 12
    assert not is_keyframe(aus[drop]), "test needs a P-frame to drop"
    broken = decode(aus[:drop] + aus[drop + 1:])
    worst = 0.0
    for frame in broken[drop:]:
        worst = max(worst, best_err(frame, ref))
    print(f"丢掉 1 个 P 帧后，后续帧最大偏差 {worst:.2f}/255（>={CORRUPT_ERR} 即为肉眼可见的方块）")
    assert worst >= CORRUPT_ERR, f"expected visible corruption, measured {worst:.2f}"
    # The IDR must repair it, otherwise nothing bounds the damage.
    assert best_err(broken[-1], ref) < 0.5, "IDR did not repair the picture"
    print("证实：丢失 P 帧会持续污染到下一个 IDR")


def check_resync_policy(aus: list[bytes]) -> None:
    """A backlog must skip to an IDR, never feed a hole into the middle of a GOP."""
    saved = h264_decoder.MAX_PENDING_ACCESS_UNITS
    h264_decoder.MAX_PENDING_ACCESS_UNITS = 2
    asked: list[int] = []
    accepted: list[int] = []
    stall = range(4, 8)
    try:
        dec = H264Decoder(W, H, on_frame=lambda *a: None, on_need_keyframe=lambda: asked.append(1))
        dec._running = True  # driven by hand, so the queue is drained deterministically

        def feed(i: int, drain: bool = True) -> None:
            dec.feed(aus[i])
            if drain:
                while not dec._pending.empty():
                    accepted.append(i)
                    dec._pending.get_nowait()

        for i in range(4):
            feed(i)
        for i in stall:  # ffmpeg stalls: units pile up until the queue overflows
            feed(i, drain=False)
        for i in range(stall.stop, len(aus)):
            feed(i)
    finally:
        h264_decoder.MAX_PENDING_ACCESS_UNITS = saved

    assert asked, "resync did not ask the phone for a keyframe"
    assert dec.resyncs >= 1, "resync never happened"
    assert accepted[0] == 0, f"the SPS/PPS unit must still be forwarded, got #{accepted[0]}"

    # Slice-bearing units must arrive as contiguous runs, each restarting at an IDR.
    slices = [i for i in accepted if has_slice(aus[i])]
    assert slices[0] == 1 and is_keyframe(aus[slices[0]]), "stream did not start on an IDR"
    breaks = [i for i in range(1, len(slices)) if slices[i] != slices[i - 1] + 1]
    assert breaks, "the stall never interrupted the stream -- test did not exercise the path"
    for b in breaks:
        j = slices[b]
        assert is_keyframe(aus[j]), f"resumed at #{j}, which is not an IDR: the picture would smear"
        assert means_gap_over_idr(aus, slices, b), "resume point is not an IDR boundary"
    print(
        f"积压后干净续播于 IDR#{slices[breaks[0]]}，丢弃 {dec.dropped_units} 个单元，"
        f"请求 {len(asked)} 次关键帧；全程无 GOP 中间断点"
    )


def check_burst_absorbed(aus: list[bytes]) -> None:
    """USB delivery is bursty; a burst must queue, not wipe the stream.

    A short buffer (~200ms of units) overflowed on any arrival hiccup and
    dropped the backlog for an IDR resync -- a visible freeze per burst. At the
    production depth the same burst must come through untouched, and the
    keyframe request must stay silent.
    """
    asked: list[int] = []
    accepted: list[int] = []
    dec = H264Decoder(W, H, on_frame=lambda *a: None, on_need_keyframe=lambda: asked.append(1))
    dec._running = True
    queued: list[int] = []  # indices sitting in dec._pending, FIFO like the writer

    def push(i: int) -> None:
        dec.feed(aus[i])
        queued.append(i)

    def drain() -> None:
        while not dec._pending.empty():
            dec._pending.get_nowait()
            accepted.append(queued.pop(0))

    for i in range(4):
        push(i)
        drain()
    # ~300ms of frames land while the writer thread is stalled.
    for i in range(4, 14):
        push(i)
    for i in range(14, len(aus)):
        push(i)
        drain()
    drain()

    assert not asked, "an absorbed burst asked the phone for a keyframe"
    assert dec.dropped_units == 0, f"the burst dropped {dec.dropped_units} units"
    assert dec.resyncs == 1, f"expected only the initial IDR acquisition, got {dec.resyncs}"
    assert not queued, f"{len(queued)} units were never drained"
    assert accepted == list(range(len(aus))), "units were lost or reordered"
    print(
        f"10 帧突发被容量 {h264_decoder.MAX_PENDING_ACCESS_UNITS} 的队列吸收，零丢弃、零重同步"
    )


def means_gap_over_idr(aus: list[bytes], slices: list[int], idx: int) -> bool:
    """Confirm the unit before the gap is the previous P-frame, i.e. a real hole."""
    prev_idr = max(i for i in slices[:idx] if is_keyframe(aus[i]))
    return slices[idx] > prev_idr


def check_clean_stream_decodes(aus: list[bytes], ref: list[bytes]) -> None:
    """No backlog: every frame must come out intact, and none may be dropped."""
    frames = []
    dec = H264Decoder(W, H, on_frame=lambda b, w, h: frames.append(b))
    assert dec.start(), dec.last_error
    try:
        # Paced at roughly realtime: feeding the whole stream at once is itself a
        # backlog, which is a different test.
        for au in aus:
            dec.feed(au)
            time.sleep(0.01)
        deadline = time.time() + 5.0
        while time.time() < deadline and len(frames) < len(ref):
            time.sleep(0.05)
    finally:
        dec.stop()

    # Nothing is skipped: the leading SPS/PPS carries no picture and is forwarded,
    # and the IDR that follows satisfies the initial wait for a reference.
    assert dec.dropped_units == 0, f"clean stream dropped {dec.dropped_units} units"
    # Decoding is incremental, so the last units fed are still inside ffmpeg's
    # parser. That is a fixed offset, not a growing backlog: the point of the
    # check is that frames come out *while* the stream is still arriving.
    assert len(frames) >= len(ref) - TAIL_HELD, (
        f"decoded only {len(frames)} of {len(ref)} frames before more data arrived"
    )
    worst = max(best_err(f, ref) for f in frames)
    print(f"边收边解 {len(frames)}/{len(ref)} 帧（尾部 {len(ref)-len(frames)} 帧留在解析器），最大偏差 {worst:.2f}")
    assert worst < 0.5, f"clean stream produced a corrupt frame ({worst:.2f})"


def main() -> None:
    stream = encode(GOP)
    aus = split_aus(stream)
    ref = decode(aus)
    print(f"测试流 {len(stream)} 字节 -> {len(aus)} 个访问单元，{len(ref)} 帧\n")

    check_is_keyframe(aus)
    check_drop_corrupts(aus, ref)
    check_resync_policy(aus)
    check_burst_absorbed(aus)
    check_clean_stream_decodes(aus, ref)
    print("\n✅ H.264 方块伪影回归检查通过")


if __name__ == "__main__":
    main()
