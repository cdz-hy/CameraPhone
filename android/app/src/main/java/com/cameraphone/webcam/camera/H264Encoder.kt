package com.cameraphone.webcam.camera

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.media.MediaFormat
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.view.Surface
import java.nio.ByteBuffer
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Hardware H.264 encoder fed straight from a camera [Surface].
 *
 * The camera renders into [inputSurface] on the GPU and the encoder consumes it
 * directly, so no frame ever passes through the CPU -- this is the same zero-copy
 * arrangement scrcpy uses. Replaces the software JPEG path, which cost ~66ms/frame
 * at 720p and capped the stream at ~15fps.
 *
 * Emits Annex-B access units. SPS/PPS are captured from the codec-config buffer
 * and prepended to every keyframe so a client can join mid-stream and recover
 * from a lost frame without an out-of-band parameter exchange.
 */
class H264Encoder(
    private val width: Int,
    private val height: Int,
    private val fps: Int,
    bitrateKbps: Int,
    private val onAccessUnit: (data: ByteArray, ptsUs: Long, keyFrame: Boolean, width: Int, height: Int) -> Unit
) {
    private val tag = "H264Encoder"
    private val bitrate = bitrateKbps.coerceIn(1500, 50_000) * 1000
    private val running = AtomicBoolean(false)

    private var codec: MediaCodec? = null
    private var drainThread: Thread? = null

    @Volatile
    private var spsPps: ByteArray? = null

    var inputSurface: Surface? = null
        private set

    var lastError: String = ""
        private set

    val outputWidth: Int get() = width
    val outputHeight: Int get() = height

    fun start(): Boolean {
        if (codec != null) return true
        val name = pickHardwareCodec()
        // Most to least demanding:
        // On Android 10+ (API 29+) we can explicitly enforce KEY_MAX_B_FRAMES = 0,
        // unlocking AVCProfileHigh (CABAC + 8x8 DCT = ~30% sharper detail at the same
        // bitrate) while keeping 0-reorder ~1-frame latency! Older APIs start at Baseline.
        val attempts = buildList {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                add(intArrayOf(FLAG_LOW_LATENCY, FLAG_PROFILE_HIGH, FLAG_MODE))
                add(intArrayOf(FLAG_LOW_LATENCY, FLAG_PROFILE_MAIN, FLAG_MODE))
            }
            add(intArrayOf(FLAG_LOW_LATENCY, FLAG_PROFILE_BASELINE, FLAG_LEVEL, FLAG_MODE))
            add(intArrayOf(FLAG_LOW_LATENCY, FLAG_PROFILE_BASELINE, FLAG_MODE))
            add(intArrayOf(FLAG_LOW_LATENCY, FLAG_MODE))
            add(intArrayOf(FLAG_PROFILE_BASELINE, FLAG_MODE))
            add(intArrayOf(FLAG_MODE))
            add(intArrayOf())
        }
        val errors = StringBuilder()
        for (flags in attempts) {
            val c = try {
                open(name, flags)
            } catch (e: Exception) {
                val msg = e.message ?: e.javaClass.simpleName
                errors.append(msg).append("; ")
                Log.w(tag, "h264 config ${flags.toList()} rejected: $msg")
                null
            }
            if (c != null) {
                codec = c
                lastError = ""
                Log.i(
                    tag,
                    "h264 encoder ${name ?: "default"} started ${width}x$height " +
                        "@$fps ${bitrate / 1000}kbps flags=${flags.toList()}"
                )
                return true
            }
        }
        lastError = errors.toString().trim().trimEnd(';')
        Log.e(tag, "no usable h264 encoder for ${width}x$height: $lastError")
        return false
    }

    /** Build, configure and start one encoder, or throw. */
    private fun open(name: String?, flags: IntArray): MediaCodec {
        val format = MediaFormat.createVideoFormat(MIME, width, height).apply {
            setInteger(
                MediaFormat.KEY_COLOR_FORMAT,
                MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface
            )
            setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
            setInteger(MediaFormat.KEY_FRAME_RATE, fps.coerceIn(1, 60))
            // 2s IDR: a 1s GOP makes every keyframe a multi-hundred-KB burst that
            // stalls adb-forward and shows up as periodic freezes at 720p. Two
            // seconds halves that burst rate; the client can still REQUEST_KEYFRAME
            // for an immediate IDR when it needs one.
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 2)
            // Tiered low-latency tuning: real-time priority, zero B-frames, operating rate,
            // and Android 11+ / Qualcomm low-latency flags. Safely skipped in lower tiers
            // if a particular SoC rejects any key during configure().
            if (flags.contains(FLAG_LOW_LATENCY)) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    runCatching { setInteger(MediaFormat.KEY_LOW_LATENCY, 1) }
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    runCatching { setInteger(MediaFormat.KEY_MAX_B_FRAMES, 0) }
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                    runCatching {
                        val colorStd = if (width >= 1280 || height >= 1280) {
                            MediaFormat.COLOR_STANDARD_BT709
                        } else {
                            MediaFormat.COLOR_STANDARD_BT601_NTSC
                        }
                        setInteger(MediaFormat.KEY_COLOR_STANDARD, colorStd)
                        setInteger(MediaFormat.KEY_COLOR_RANGE, MediaFormat.COLOR_RANGE_LIMITED)
                        setInteger(MediaFormat.KEY_COLOR_TRANSFER, MediaFormat.COLOR_TRANSFER_SDR_VIDEO)
                    }
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                    runCatching { setInteger(MediaFormat.KEY_PRIORITY, 0) } // 0 = realtime
                    runCatching { setInteger(MediaFormat.KEY_OPERATING_RATE, fps.coerceIn(1, 60)) }
                }
                runCatching {
                    setInteger("vendor.qti-ext-enc-low-latency.enable", 1)
                    setInteger("low-latency", 1)
                }
            }
            // High Profile (CABAC + 8x8 DCT) with KEY_MAX_B_FRAMES=0 yields far sharper
            // fine detail than Baseline at the exact same bitrate and ~1-frame latency.
            when {
                flags.contains(FLAG_PROFILE_HIGH) -> {
                    setInteger(
                        MediaFormat.KEY_PROFILE,
                        MediaCodecInfo.CodecProfileLevel.AVCProfileHigh
                    )
                }
                flags.contains(FLAG_PROFILE_MAIN) -> {
                    setInteger(
                        MediaFormat.KEY_PROFILE,
                        MediaCodecInfo.CodecProfileLevel.AVCProfileMain
                    )
                }
                flags.contains(FLAG_PROFILE_BASELINE) -> {
                    setInteger(
                        MediaFormat.KEY_PROFILE,
                        MediaCodecInfo.CodecProfileLevel.AVCProfileBaseline
                    )
                }
            }
            // Level 4 is exactly the 1080p30 ceiling and many encoders reject it;
            // only pin it when it is comfortably above what we are asking for.
            if (flags.contains(FLAG_LEVEL) && !exceedsLevel4()) {
                setInteger(
                    MediaFormat.KEY_LEVEL,
                    MediaCodecInfo.CodecProfileLevel.AVCLevel4
                )
            }
            if (flags.contains(FLAG_MODE)) {
                // VBR spreads keyframe cost instead of CBR's hard ceiling + spill,
                // which adb-forward turns into periodic stalls.
                setInteger(
                    MediaFormat.KEY_BITRATE_MODE,
                    MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR
                )
            }
        }
        val c = if (name != null) MediaCodec.createByCodecName(name) else MediaCodec.createEncoderByType(MIME)
        try {
            c.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            inputSurface = c.createInputSurface()
            c.start()
        } catch (e: Exception) {
            runCatching { inputSurface?.release() }
            inputSurface = null
            runCatching { c.release() }
            throw e
        }
        return c
    }

    /**
     * True when this mode has no comfortable headroom under Level 4.
     *
     * 1080p30 is 244800 macroblocks/s against Level 4's 245760 -- valid on paper
     * but with 0.4% margin, and encoders reject it often enough that pinning the
     * level there is not worth the risk of losing hardware encoding entirely.
     */
    private fun exceedsLevel4(): Boolean {
        val mbW = (width + 15) / 16
        val mbH = (height + 15) / 16
        return mbW.toLong() * mbH.toLong() * fps.coerceIn(1, 60) > 240_000L
    }

    /**
     * Prefer a hardware encoder.
     *
     * `createEncoderByType` is free to hand back a software encoder, which is
     * several times slower and would defeat the point of this path.
     */
    private fun pickHardwareCodec(): String? {
        return try {
            var software: String? = null
            for (info in MediaCodecList(MediaCodecList.REGULAR_CODECS).codecInfos) {
                if (!info.isEncoder) continue
                if (info.supportedTypes.none { it.equals(MIME, true) }) continue
                val caps = try {
                    info.getCapabilitiesForType(MIME)
                } catch (e: Exception) {
                    continue
                }
                if (!caps.colorFormats.contains(
                        MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface
                    )
                ) {
                    continue
                }
                val hardware = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    info.isHardwareAccelerated
                } else {
                    val n = info.name.lowercase()
                    !n.contains("google") && !n.contains("c2.android") && !n.contains("sw.")
                }
                if (hardware) return info.name
                if (software == null) software = info.name
            }
            software
        } catch (e: Exception) {
            Log.w(tag, "codec enumeration failed, using default", e)
            null
        }
    }

    fun startDrain() {
        if (!running.compareAndSet(false, true)) return
        drainThread = Thread({ drainLoop() }, "H264Drain").also {
            it.isDaemon = true
            it.start()
        }
    }

    /** Ask the encoder for an immediate IDR (used when a client connects). */
    fun requestKeyFrame() {
        val c = codec ?: return
        try {
            c.setParameters(Bundle().apply {
                // 1 means "request a sync frame"; 0 means "do not request", so a
                // zero here silently ignored every request and the client had to
                // wait out the whole GOP instead of recovering in a frame or two.
                putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 1)
            })
        } catch (e: Exception) {
            Log.w(tag, "requestKeyFrame failed", e)
        }
    }

    private fun drainLoop() {
        val info = MediaCodec.BufferInfo()
        while (running.get()) {
            val c = codec ?: break
            val index = try {
                c.dequeueOutputBuffer(info, DEQUEUE_TIMEOUT_US)
            } catch (e: Exception) {
                Log.w(tag, "dequeueOutputBuffer failed", e)
                break
            }
            when {
                index == MediaCodec.INFO_TRY_AGAIN_LATER -> continue

                index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                    captureSpsPpsFromFormat(c)
                }

                index >= 0 -> {
                    try {
                        handleOutput(c, index, info)
                    } catch (e: Exception) {
                        Log.w(tag, "output buffer handling failed", e)
                    } finally {
                        runCatching { c.releaseOutputBuffer(index, false) }
                    }
                }
            }
        }
    }

    private fun captureSpsPpsFromFormat(c: MediaCodec) {
        try {
            val f = c.outputFormat
            val parts = listOfNotNull(f.getByteBuffer("csd-0"), f.getByteBuffer("csd-1"))
            if (parts.isEmpty()) return
            spsPps = concat(parts)
            Log.i(tag, "csd captured from output format (${spsPps?.size} bytes)")
        } catch (e: Exception) {
            Log.w(tag, "read csd from format failed", e)
        }
    }

    private fun handleOutput(c: MediaCodec, index: Int, info: MediaCodec.BufferInfo) {
        if (info.size <= 0) return
        val buf = c.getOutputBuffer(index) ?: return
        val data = ByteArray(info.size)
        buf.position(info.offset)
        buf.limit(info.offset + info.size)
        buf.get(data, 0, info.size)

        if (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) {
            // Annex-B SPS+PPS; kept to prepend onto every keyframe.
            spsPps = data
            Log.i(tag, "csd captured from codec-config buffer (${data.size} bytes)")
            return
        }

        val keyFrame = info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0
        val payload = if (keyFrame) withParameterSets(data) else data
        onAccessUnit(payload, info.presentationTimeUs, keyFrame, width, height)
    }

    private fun withParameterSets(frame: ByteArray): ByteArray {
        val ps = spsPps ?: return frame
        // Most encoders already inline SPS/PPS on IDRs; don't duplicate it.
        if (startsWithStartCode(frame) && looksLikeSps(frame)) return frame
        val out = ByteArray(ps.size + frame.size)
        System.arraycopy(ps, 0, out, 0, ps.size)
        System.arraycopy(frame, 0, out, ps.size, frame.size)
        return out
    }

    private fun startsWithStartCode(data: ByteArray): Boolean =
        data.size >= 4 && data[0] == 0.toByte() && data[1] == 0.toByte() &&
            (data[2] == 1.toByte() || (data[2] == 0.toByte() && data[3] == 1.toByte()))

    /** NAL type 7 == SPS. */
    private fun looksLikeSps(data: ByteArray): Boolean {
        var i = 0
        while (i + 4 < data.size) {
            if (data[i] == 0.toByte() && data[i + 1] == 0.toByte() && data[i + 2] == 1.toByte()) {
                return (data[i + 3].toInt() and 0x1F) == 7
            }
            i++
        }
        return false
    }

    private fun concat(parts: List<ByteBuffer>): ByteArray {
        var size = 0
        for (p in parts) size += p.remaining()
        val out = ByteArray(size)
        var off = 0
        for (p in parts) {
            val dup = p.duplicate()
            dup.rewind()
            val n = dup.remaining()
            dup.get(out, off, n)
            off += n
        }
        return out
    }

    fun stop() {
        running.set(false)
        drainThread?.let { t ->
            runCatching { t.join(500) }
        }
        drainThread = null
        val c = codec
        codec = null
        if (c != null) {
            runCatching { c.stop() }
            runCatching { c.release() }
        }
        runCatching { inputSurface?.release() }
        inputSurface = null
        spsPps = null
    }

    companion object {
        const val MIME = "video/avc"
        private const val DEQUEUE_TIMEOUT_US = 10_000L
        private const val FLAG_PROFILE_BASELINE = 1
        private const val FLAG_LEVEL = 2
        private const val FLAG_MODE = 4
        private const val FLAG_LOW_LATENCY = 8
        private const val FLAG_PROFILE_HIGH = 16
        private const val FLAG_PROFILE_MAIN = 32
    }
}
