package com.cameraphone.webcam.camera

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.util.Range
import android.util.Size
import androidx.camera.camera2.interop.Camera2Interop
import androidx.camera.core.Camera
import androidx.camera.core.CameraSelector
import androidx.camera.core.ExtendableBuilder
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.AspectRatioStrategy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleOwner
import com.cameraphone.webcam.data.CameraFacing
import com.cameraphone.webcam.net.Protocol
import com.cameraphone.webcam.net.StartStreamRequest
import java.io.ByteArrayOutputStream
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong

class CameraController(
    private val context: Context,
    @Volatile private var onFrame: (
        data: ByteArray,
        width: Int,
        height: Int,
        ptsUs: Long,
        codec: Int,
        keyFrame: Boolean
    ) -> Unit
) {
    private val tag = "CameraController"
    private val analysisExecutor = Executors.newSingleThreadExecutor()
    private var cameraProvider: ProcessCameraProvider? = null
    private var camera: Camera? = null
    private var preview: Preview? = null
    private var analysis: ImageAnalysis? = null
    private val active = AtomicBoolean(false)
    private val frameCount = AtomicLong(0)
    private val lastFpsTs = AtomicLong(0L)
    private val fpsWindow = AtomicLong(0L)
    private var measuredFps = 0
    private val lastEmitNs = AtomicLong(0L)
    private val encodeTotalNs = AtomicLong(0)
    private val encodeSamples = AtomicLong(0)

    // Reused encode scratch buffers (single analysis thread).
    private var nv21Buf: ByteArray = ByteArray(0)
    private var workBuf: ByteArray = ByteArray(0)
    private var vRowScratch: ByteArray = ByteArray(0)
    private var uRowScratch: ByteArray = ByteArray(0)
    private var jpegOut = ByteArrayOutputStream(256 * 1024)

    @Volatile private var jpegQuality = 80
    @Volatile private var baseQuality = 80
    @Volatile private var mirror = false
    @Volatile private var facing = CameraFacing.BACK
    @Volatile private var targetFps = 30
    @Volatile private var wantFlash = false
    @Volatile private var previewEnabled = true
    @Volatile private var autoAdapt = true
    /** True while a START_STREAM session is bound (vs local preview only). */
    @Volatile private var streamingSession = false
    @Volatile private var previewView: androidx.camera.view.PreviewView? = null
    @Volatile private var lastOwner: LifecycleOwner? = null
    @Volatile private var currentWidth = 1280
    @Volatile private var currentHeight = 720
    private var lowFpsTicks = 0

    // Hardware H.264 path (scrcpy-style: camera -> encoder input surface, no CPU copy).
    @Volatile private var useH264 = false
    @Volatile private var bitrateKbps = 4000
    private var encoder: H264Encoder? = null
    private val encoderExecutor = Executors.newSingleThreadExecutor()
    private val encoderLock = Any()
    private val bindGeneration = java.util.concurrent.atomic.AtomicInteger(0)
    private val mainHandler = Handler(Looper.getMainLooper())
    private var fallbackRunnable: Runnable? = null

    var onFpsChanged: ((Int) -> Unit)? = null
    var onError: ((String) -> Unit)? = null

    /**
     * Fires once the encoder surface is live with its real resolution. This can
     * differ from the requested size -- CameraX swaps the axes for the target
     * rotation -- and the client needs the truth to size its virtual camera.
     */
    var onStreamSize: ((Int, Int) -> Unit)? = null

    fun setPreviewEnabled(enabled: Boolean) {
        previewEnabled = enabled
    }

    fun setAutoAdapt(enabled: Boolean) {
        autoAdapt = enabled
        if (!enabled) {
            lowFpsTicks = 0
        }
    }

    fun setFlash(enabled: Boolean) {
        wantFlash = enabled
        applyFlash(enabled)
    }

    fun updateOnFrame(
        callback: (
            data: ByteArray,
            width: Int,
            height: Int,
            ptsUs: Long,
            codec: Int,
            keyFrame: Boolean
        ) -> Unit
    ) {
        onFrame = callback
    }

    fun attachPreview(view: androidx.camera.view.PreviewView) {
        previewView = view
    }

    fun detachPreview(view: androidx.camera.view.PreviewView? = null) {
        if (view == null || previewView === view) {
            previewView = null
            val prev = preview
            if (prev != null) {
                val clear = Runnable {
                    runCatching { prev.setSurfaceProvider(null) }
                }
                if (Looper.myLooper() == Looper.getMainLooper()) {
                    clear.run()
                } else {
                    mainHandler.post(clear)
                }
            }
        }
    }

    fun hasCameraPermission(): Boolean {
        return ContextCompat.checkSelfPermission(
            context, Manifest.permission.CAMERA
        ) == PackageManager.PERMISSION_GRANTED
    }

    @SuppressLint("UnsafeOptInUsageError")
    fun start(
        lifecycleOwner: LifecycleOwner,
        request: StartStreamRequest? = null,
        fallback: com.cameraphone.webcam.data.StreamSettings? = null
    ) {
        val width = request?.width ?: fallback?.width ?: 1280
        val height = request?.height ?: fallback?.height ?: 720
        val fps = request?.fps ?: fallback?.fps ?: 30
        val quality = request?.jpegQuality ?: fallback?.jpegQuality ?: 80
        val camName = request?.camera ?: fallback?.camera?.name ?: CameraFacing.BACK.name
        facing = if (camName.equals("FRONT", true)) CameraFacing.FRONT else CameraFacing.BACK
        jpegQuality = quality.coerceIn(30, 95)
        baseQuality = jpegQuality
        encodeTotalNs.set(0)
        encodeSamples.set(0)
        mirror = request?.mirror ?: fallback?.mirror ?: false
        wantFlash = request?.flash ?: fallback?.flash ?: false
        targetFps = fps.coerceIn(1, 60)
        previewEnabled = fallback?.previewEnabled ?: previewEnabled
        autoAdapt = fallback?.autoAdapt ?: autoAdapt
        lowFpsTicks = 0
        useH264 = (request?.codec ?: "H264").equals(H264_CODEC_NAME, ignoreCase = true)
        streamingSession = request != null
        bitrateKbps = (request?.bitrateKbps ?: 6000).coerceIn(1500, 50000)

        if (!hasCameraPermission()) {
            Log.e(tag, "camera permission missing")
            onError?.invoke("相机权限未授予")
            return
        }

        val gen = bindGeneration.incrementAndGet()
        val providerFuture = ProcessCameraProvider.getInstance(context)
        providerFuture.addListener({
            if (bindGeneration.get() != gen) return@addListener
            try {
                val provider = providerFuture.get()
                cameraProvider = provider
                if (useH264) {
                    bindH264(provider, lifecycleOwner, width, height, targetFps)
                } else {
                    bindCamera(provider, lifecycleOwner, width, height, targetFps)
                }
                active.set(true)
            } catch (e: Exception) {
                Log.e(tag, "bind camera failed", e)
                onError?.invoke("相机启动失败: ${e.message ?: e.javaClass.simpleName}")
            }
        }, ContextCompat.getMainExecutor(context))
    }

    /**
     * Bind the camera straight into a hardware H.264 encoder's input surface.
     *
     * The camera renders into the encoder surface on the GPU, so no frame is ever
     * touched by the CPU. The encoder is built from [SurfaceRequest.resolution]
     * rather than a guess, so the codec always matches what the camera produces.
     *
     * Falls back to MJPEG if the device has no usable AVC encoder.
     */
    private fun bindH264(
        provider: ProcessCameraProvider,
        lifecycleOwner: LifecycleOwner,
        width: Int,
        height: Int,
        fps: Int
    ) {
        val gen = bindGeneration.incrementAndGet()
        lastOwner = lifecycleOwner
        currentWidth = width
        currentHeight = height
        cancelFallback()
        provider.unbindAll()
        stopEncoder()

        val selector = if (facing == CameraFacing.FRONT) {
            CameraSelector.DEFAULT_FRONT_CAMERA
        } else {
            CameraSelector.DEFAULT_BACK_CAMERA
        }

        val targetSize = pickClosestSize(width, height)
        // The rate the sensor will actually hold, which is what the encoder must be
        // told: KEY_FRAME_RATE feeds rate control, so claiming 60 on a 30fps stream
        // halves the bits available per frame and shows up as blur.
        val fpsRange = fixedFpsRangeFor(fps)
        val effectiveFps = fpsRange?.upper ?: fps
        val encoderPreviewBuilder = Preview.Builder()
            .setResolutionSelector(buildResolutionSelector(targetSize))
            .setTargetRotation(displayRotation())
        applyLowLatencyCapture(encoderPreviewBuilder, fpsRange)
        val encoderPreview = encoderPreviewBuilder.build()

        // Rejected by CameraX when it cannot share the camera; not fatal.
        // Match the encoder's aspect ratio + FPS range so dual-preview never forces
        // CameraX to fall back from 16:9 (1920x1080) to 4:3 (1600x1200) or clamp 60fps.
        val uiTargetSize = if (targetSize.width > 1280) {
            Size(1280, (1280 * targetSize.height) / targetSize.width.coerceAtLeast(1))
        } else {
            targetSize
        }
        val uiPreview = if (previewEnabled && previewView != null) {
            Preview.Builder()
                .setResolutionSelector(buildResolutionSelector(uiTargetSize))
                .setTargetRotation(displayRotation())
                .also { applyFpsRange(it, fpsRange) }
                .build()
                .also { p -> previewView?.let { p.setSurfaceProvider(it.surfaceProvider) } }
        } else {
            null
        }

        val mainExecutor = ContextCompat.getMainExecutor(context)
        val encoderStarted = java.util.concurrent.atomic.AtomicBoolean(false)

        encoderPreview.setSurfaceProvider(mainExecutor) { request ->
            // provideSurface may be called from any thread; build the codec off the
            // main thread so the camera session is not blocked on MediaCodec setup.
            encoderExecutor.execute {
                if (bindGeneration.get() != gen) {
                    runCatching { request.willNotProvideSurface() }
                    return@execute
                }
                val w = request.resolution.width
                val h = request.resolution.height
                val enc = H264Encoder(w, h, effectiveFps, bitrateKbps) { data, pts, key, fw, fh ->
                    updateFps(System.nanoTime())
                    onFrame(data, fw, fh, pts, Protocol.CODEC_H264, key)
                }
                if (!enc.start()) {
                    onError?.invoke("硬件 H.264 编码器不可用：${enc.lastError}")
                    // Unblock CameraX: without this the SurfaceRequest hangs.
                    runCatching { request.willNotProvideSurface() }
                    return@execute
                }
                val surface = synchronized(encoderLock) {
                    if (bindGeneration.get() != gen) {
                        null
                    } else {
                        encoder = enc
                        enc.inputSurface
                    }
                }
                if (surface == null) {
                    runCatching { enc.stop() }
                    runCatching { request.willNotProvideSurface() }
                    return@execute
                }
                encoderStarted.set(true)
                currentWidth = w
                currentHeight = h
                onStreamSize?.invoke(w, h)
                enc.startDrain()
                enc.requestKeyFrame()
                Log.i(tag, "h264 surface ${w}x$h")
                request.provideSurface(surface, encoderExecutor) { }
            }
        }

        val useCases = if (uiPreview != null) {
            try {
                provider.bindToLifecycle(lifecycleOwner, selector, encoderPreview, uiPreview)
            } catch (e: Exception) {
                Log.w(tag, "encoder+ui preview bind rejected, using encoder only", e)
                provider.bindToLifecycle(lifecycleOwner, selector, encoderPreview)
            }
        } else {
            provider.bindToLifecycle(lifecycleOwner, selector, encoderPreview)
        }
        camera = useCases
        // Do NOT await on the main thread: the SurfaceRequest callback is also
        // posted to the main executor and would deadlock the latch.
        val fallback = Runnable {
            if (bindGeneration.get() == gen && !encoderStarted.get() && useH264 && active.get()) {
                Log.e(tag, "h264 encoder unavailable, falling back to MJPEG")
                useH264 = false
                onError?.invoke("硬件 H.264 不可用，已回退 MJPEG")
                try {
                    bindCamera(provider, lifecycleOwner, width, height, targetFps)
                } catch (e: Exception) {
                    Log.e(tag, "mjpeg fallback bind failed", e)
                }
            }
        }
        fallbackRunnable = fallback
        mainHandler.postDelayed(fallback, 2000)
        applyFlash(wantFlash)
        Log.i(
            tag,
            "camera bound (h264) ${targetSize.width}x${targetSize.height} " +
                "fps=$fps pinned=${fpsRange ?: "none"} encoder=${effectiveFps}fps " +
                "facing=$facing preview=${uiPreview != null} bitrate=${bitrateKbps}kbps"
        )
    }

    private fun displayRotation(): Int {
        return try {
            val wm = context.getSystemService(Context.WINDOW_SERVICE) as android.view.WindowManager
            @Suppress("DEPRECATION")
            wm.defaultDisplay.rotation
        } catch (e: Exception) {
            android.view.Surface.ROTATION_0
        }
    }

    /**
     * A frame-rate range the sensor can actually hold, or null to leave it alone.
     *
     * CameraX exposes no frame-rate control for Preview or ImageAnalysis, so
     * without this the stream ran at whatever the camera felt like: asking for 15
     * or 60 changed nothing, and the encoder was told a rate it never received --
     * which mis-informs rate control and thins the bitrate per frame.
     *
     * CONTROL_AE_TARGET_FPS_RANGE is the camera2 lever, and it only pins the rate
     * when min == max. Only a fixed range is used, because asking for one the
     * device does not support can fail capture-session configuration outright --
     * that would cost the whole stream, not just the frame rate.
     */
    private fun fixedFpsRangeFor(fps: Int): Range<Int>? {
        return try {
            val manager = context.getSystemService(Context.CAMERA_SERVICE) as? CameraManager
                ?: return null
            val wantFacing = if (facing == CameraFacing.FRONT) {
                CameraCharacteristics.LENS_FACING_FRONT
            } else {
                CameraCharacteristics.LENS_FACING_BACK
            }
            val id = manager.cameraIdList.firstOrNull { cid ->
                manager.getCameraCharacteristics(cid)
                    .get(CameraCharacteristics.LENS_FACING) == wantFacing
            } ?: return null
            val available = manager.getCameraCharacteristics(id)
                .get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)
                ?: return null
            // 1. Exact fixed range [fps, fps] (e.g. [60, 60] or [30, 30])
            available.firstOrNull { it.lower == fps && it.upper == fps }
                // 2. Variable range reaching target fps with highest lower bound (e.g. [30, 60] for 60fps)
                ?: available.filter { it.upper == fps }.maxByOrNull { it.lower }
                // 3. Fixed range closest to requested fps
                ?: available.filter { it.lower == it.upper }.minByOrNull { kotlin.math.abs(it.upper - fps) }
                // 4. Any range that can reach target fps
                ?: available.filter { it.upper >= fps }.minByOrNull { it.upper }
                // 5. Maximum available fps on this sensor
                ?: available.maxByOrNull { it.upper }
        } catch (e: Exception) {
            Log.w(tag, "frame-rate range lookup failed", e)
            null
        }
    }

    /** Pin the sensor to [range] on a use-case builder, if we have one. */
    private fun applyFpsRange(builder: ExtendableBuilder<*>, range: Range<Int>?) {
        if (range == null) return
        try {
            Camera2Interop.Extender(builder).setCaptureRequestOption(
                CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, range
            )
        } catch (e: Exception) {
            Log.w(tag, "cannot pin frame rate to $range", e)
        }
    }

    /**
     * Build a CameraX [ResolutionSelector] that strictly prefers the requested
     * aspect ratio (e.g. 16:9 1920x1080 over 4:3 1600x1200) and picks the closest
     * supported sensor size, preventing CameraX from silently falling back to 4:3.
     */
    private fun buildResolutionSelector(target: Size): ResolutionSelector {
        val targetLong = maxOf(target.width, target.height)
        val targetShort = minOf(target.width, target.height).coerceAtLeast(1)
        val targetRatio = targetLong.toDouble() / targetShort.toDouble()
        val is16by9 = kotlin.math.abs(targetRatio - 16.0 / 9.0) < 0.08
        val aspectStrategy = if (is16by9) {
            AspectRatioStrategy.RATIO_16_9_FALLBACK_AUTO_STRATEGY
        } else {
            AspectRatioStrategy.RATIO_4_3_FALLBACK_AUTO_STRATEGY
        }
        val resStrategy = ResolutionStrategy(
            target,
            ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER
        )
        val targetArea = target.width.toLong() * target.height.toLong()
        return ResolutionSelector.Builder()
            .setAspectRatioStrategy(aspectStrategy)
            .setResolutionStrategy(resStrategy)
            .setResolutionFilter { supportedSizes, _ ->
                val sameAspect = supportedSizes.filter { s ->
                    val sl = maxOf(s.width, s.height)
                    val ss = minOf(s.width, s.height)
                    ss > 0 && kotlin.math.abs(sl.toDouble() / ss.toDouble() - targetRatio) < 0.05
                }
                val pool = sameAspect.ifEmpty { supportedSizes }
                pool.sortedBy { s ->
                    kotlin.math.abs(s.width.toLong() * s.height.toLong() - targetArea)
                }
            }
            .build()
    }

    /**
     * Minimize ISP buffering latency while preserving native optical/ISP sharpness:
     * disable electronic video stabilization (EIS buffers 3-6 frames = 50-100ms
     * and crops/softens the image), pin sensor FPS, and enable smooth continuous
     * video autofocus. Do NOT force EDGE_MODE_FAST or NOISE_REDUCTION_MODE_FAST,
     * which disable flagship ISP detail enhancement and visibly blur fine text.
     */
    private fun applyLowLatencyCapture(builder: ExtendableBuilder<*>, range: Range<Int>?) {
        applyFpsRange(builder, range)
        val ext = Camera2Interop.Extender(builder)
        runCatching {
            ext.setCaptureRequestOption(
                CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE,
                CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF
            )
        }
        runCatching {
            ext.setCaptureRequestOption(
                CaptureRequest.CONTROL_AF_MODE,
                CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO
            )
        }
    }

    private fun cancelFallback() {
        fallbackRunnable?.let { mainHandler.removeCallbacks(it) }
        fallbackRunnable = null
    }

    private fun stopEncoder() {
        val enc = synchronized(encoderLock) {
            val current = encoder
            encoder = null
            current
        }
        enc?.stop()
    }

    private fun bindCamera(
        provider: ProcessCameraProvider,
        lifecycleOwner: LifecycleOwner,
        width: Int,
        height: Int,
        fps: Int
    ) {
        bindGeneration.incrementAndGet()
        lastOwner = lifecycleOwner
        currentWidth = width
        currentHeight = height
        cancelFallback()
        stopEncoder()
        provider.unbindAll()
        val selector = if (facing == CameraFacing.FRONT) {
            CameraSelector.DEFAULT_FRONT_CAMERA
        } else {
            CameraSelector.DEFAULT_BACK_CAMERA
        }

        val enablePreview = previewEnabled && previewView != null
        // Software MJPEG cannot keep 720p30 on most phones; a second Preview
        // use case steals GPU/CPU from YUV→JPEG. Skip it while streaming MJPEG.
        val skipUiPreview = !useH264 && streamingSession
        val previewUseCase = if (enablePreview && !skipUiPreview) {
            Preview.Builder().build().also { p ->
                previewView?.let { p.setSurfaceProvider(it.surfaceProvider) }
            }
        } else {
            null
        }

        val targetSize = pickClosestSize(width, height)
        // Soft cap for the software MJPEG path when auto-adapt is enabled: 1280x720
        // balances sharpness with fast bulk-copy YUV->JPEG encoding; slower SoCs still
        // auto-step down cleanly via maybeDownscale().
        val mjpegCap = if (!useH264 && autoAdapt) Size(1280, 720) else null
        val analysisSize = if (mjpegCap != null &&
            targetSize.width * targetSize.height > mjpegCap.width * mjpegCap.height
        ) {
            mjpegCap
        } else {
            targetSize
        }
        val analysisBuilder = ImageAnalysis.Builder()
            .setResolutionSelector(buildResolutionSelector(analysisSize))
            .setTargetRotation(displayRotation())
            .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
            .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_YUV_420_888)
        // Pin sensor FPS and disable EIS latency buffer on MJPEG capture too.
        applyLowLatencyCapture(analysisBuilder, fixedFpsRangeFor(fps))
        val analysisUseCase = analysisBuilder.build()

        analysisUseCase.setAnalyzer(analysisExecutor) { imageProxy ->
            if (!active.get()) {
                imageProxy.close()
                return@setAnalyzer
            }
            try {
                // Pace by measured encode cost so CPU-bound phones don't thrash.
                val nowNs = System.nanoTime()
                val last = lastEmitNs.get()
                val encodeAvg = encodeSamples.get().takeIf { it > 0 }?.let {
                    encodeTotalNs.get() / it
                } ?: 0L
                val minIntervalNs = maxOf(
                    1_000_000_000L / targetFps.coerceAtLeast(1),
                    encodeAvg.coerceAtMost(200_000_000L)
                )
                if (last != 0L && nowNs - last < minIntervalNs) {
                    return@setAnalyzer
                }
                lastEmitNs.set(nowNs)
                val rotationDegrees = imageProxy.imageInfo.rotationDegrees
                val t0 = System.nanoTime()
                val encoded = yuv420ToJpeg(imageProxy, jpegQuality, mirror, rotationDegrees)
                val encodeNs = System.nanoTime() - t0
                if (encoded != null) {
                    // pickClosestSize may bind something other than the request;
                    // tell the client once, so its virtual camera is not rescaled.
                    if (encoded.second != currentWidth || encoded.third != currentHeight) {
                        currentWidth = encoded.second
                        currentHeight = encoded.third
                        onStreamSize?.invoke(currentWidth, currentHeight)
                    }
                    val now = System.nanoTime()
                    // MJPEG frames are independently decodable, so every one of
                    // them is a valid restart point.
                    onFrame(
                        encoded.first, encoded.second, encoded.third, now / 1000,
                        Protocol.CODEC_MJPEG, true
                    )
                    updateFps(now)
                    encodeTotalNs.addAndGet(encodeNs)
                    encodeSamples.incrementAndGet()
                    maybeAdaptQuality(encodeNs)
                }
            } catch (e: Exception) {
                Log.w(tag, "frame encode failed", e)
            } finally {
                imageProxy.close()
            }
        }

        preview = previewUseCase
        analysis = analysisUseCase
        camera = if (previewUseCase != null) {
            provider.bindToLifecycle(
                lifecycleOwner,
                selector,
                previewUseCase,
                analysisUseCase
            )
        } else {
            provider.bindToLifecycle(
                lifecycleOwner,
                selector,
                analysisUseCase
            )
        }
        applyFlash(wantFlash)
        Log.i(
            tag,
            "camera bound ${targetSize.width}x${targetSize.height} fps=$fps facing=$facing preview=$enablePreview"
        )
    }

    private fun applyFlash(enabled: Boolean) {
        val cam = camera ?: return
        if (cam.cameraInfo.hasFlashUnit()) {
            cam.cameraControl.enableTorch(enabled)
        }
    }

    private fun pickClosestSize(width: Int, height: Int): Size {
        // Reject candidates that would change the aspect ratio (>2% off), then take
        // the closest area. Scoring area and aspect together let a 4:3 size win over
        // a correctly-shaped 16:9 one, which both stretched the image and shrank it
        // by less than asked.
        val candidates = listOf(
            Size(1920, 1080), Size(1600, 1200), Size(1440, 1080),
            Size(1280, 960), Size(1280, 720), Size(1024, 768),
            Size(960, 540), Size(854, 480),
            Size(960, 720), Size(800, 600), Size(640, 480), Size(640, 360)
        )
        val targetAspect = width.toDouble() / height
        val targetArea = width.toLong() * height.toLong()
        val sameAspect = candidates.filter { s ->
            kotlin.math.abs(s.width.toDouble() / s.height - targetAspect) < 0.02
        }
        return (sameAspect.ifEmpty { candidates }).minByOrNull { s ->
            kotlin.math.abs(s.width.toLong() * s.height.toLong() - targetArea)
        } ?: Size(width, height)
    }

    private fun updateFps(nowNs: Long) {
        frameCount.incrementAndGet()
        val last = lastFpsTs.get()
        if (last == 0L) {
            lastFpsTs.set(nowNs)
            fpsWindow.set(0)
            return
        }
        fpsWindow.incrementAndGet()
        val elapsed = nowNs - last
        if (elapsed >= 1_000_000_000L) {
            measuredFps = (fpsWindow.get() * 1_000_000_000L / elapsed).toInt()
            onFpsChanged?.invoke(measuredFps)
            lastFpsTs.set(nowNs)
            fpsWindow.set(0)
            maybeDownscale()
        }
    }

    /** If FPS stays low, rebind at a smaller analysis resolution (keeps stream alive). */
    private fun maybeDownscale() {
        if (!autoAdapt) {
            lowFpsTicks = 0
            return
        }
        // Only the software path is CPU-bound enough to gain from this. On the
        // H.264 path it would silently override the resolution the user picked.
        if (useH264) {
            lowFpsTicks = 0
            return
        }
        val fps = measuredFps
        // Software JPEG: step down cleanly if sustained FPS is low, and guard against
        // rebinding to the exact same resolution (e.g. 853x480 snapping back to 854x480).
        if (fps in 1 until 18 && currentWidth * currentHeight > 640 * 360) {
            lowFpsTicks++
            if (lowFpsTicks >= 2) {
                lowFpsTicks = 0
                val curMin = minOf(currentWidth, currentHeight)
                val newH = when {
                    curMin > 720 -> 720
                    curMin > 480 -> 480
                    curMin > 360 -> 360
                    else -> return
                }
                val newW = (newH * 16) / 9
                val nextSize = pickClosestSize(newW, newH)
                if (nextSize.width.toLong() * nextSize.height.toLong() >=
                    currentWidth.toLong() * currentHeight.toLong()
                ) {
                    return
                }
                Log.i(tag, "low fps=$fps, downscale to ${nextSize.width}x${nextSize.height}")
                val owner = lastOwner ?: return
                val provider = cameraProvider ?: return
                currentWidth = nextSize.width
                currentHeight = nextSize.height
                val curGen = bindGeneration.get()
                ContextCompat.getMainExecutor(context).execute {
                    if (bindGeneration.get() != curGen || !active.get()) return@execute
                    try {
                        bindCamera(provider, owner, nextSize.width, nextSize.height, targetFps)
                        active.set(true)
                    } catch (e: Exception) {
                        Log.w(tag, "downscale rebind failed", e)
                    }
                }
            }
        } else if (fps >= (targetFps * 8) / 10) {
            lowFpsTicks = 0
        }
    }

    fun currentFps(): Int = measuredFps

    /** Drop JPEG quality when encode/FPS cannot keep up; recover slowly when healthy. */
    private fun maybeAdaptQuality(encodeNs: Long) {
        if (!autoAdapt) return
        val samples = encodeSamples.get()
        if (samples < 8) return
        val avgEncodeMs = encodeTotalNs.get() / samples / 1_000_000.0
        encodeTotalNs.set(0)
        encodeSamples.set(0)
        val budgetMs = 1000.0 / targetFps.coerceAtLeast(1)
        val fps = measuredFps
        if (avgEncodeMs > budgetMs * 0.70 || (fps in 1 until (targetFps * 6) / 10)) {
            if (jpegQuality > MIN_ADAPTIVE_QUALITY) {
                val next = (jpegQuality - 8).coerceAtLeast(MIN_ADAPTIVE_QUALITY)
                if (next != jpegQuality) {
                    jpegQuality = next
                    Log.i(tag, "adaptive quality -> $next (encode=${avgEncodeMs.toInt()}ms fps=$fps)")
                }
            }
        } else if (avgEncodeMs < budgetMs * 0.40 && fps >= (targetFps * 9) / 10 && jpegQuality < baseQuality) {
            val next = (jpegQuality + 1).coerceAtMost(baseQuality)
            jpegQuality = next
        }
    }

    fun switchCamera() {
        facing = if (facing == CameraFacing.BACK) CameraFacing.FRONT else CameraFacing.BACK
    }

    fun currentFacing(): CameraFacing = facing

    /**
     * Force an IDR now. The client asks for this after dropping frames, so it can
     * rebuild its reference picture immediately instead of waiting out the GOP.
     * No-op on the MJPEG path, which has no inter-frame prediction.
     */
    fun requestKeyFrame() {
        encoder?.requestKeyFrame()
    }

    fun stop() {
        bindGeneration.incrementAndGet()
        active.set(false)
        cancelFallback()
        stopEncoder()
        // Callers reach here from StreamServer coroutines (background threads), but
        // CameraX requires unbind on the main thread -- otherwise it throws
        // IllegalStateException and the camera is silently never released.
        val provider = cameraProvider
        if (provider != null) {
            val unbind = Runnable {
                try {
                    provider.unbindAll()
                } catch (e: Exception) {
                    Log.w(tag, "unbind failed", e)
                }
            }
            if (Looper.myLooper() == Looper.getMainLooper()) {
                unbind.run()
            } else {
                Handler(Looper.getMainLooper()).post(unbind)
            }
        }
        camera = null
        preview = null
        analysis = null
        lastOwner = null
        measuredFps = 0
        runCatching {
            analysisExecutor.execute {
                nv21Buf = ByteArray(0)
                workBuf = ByteArray(0)
                vRowScratch = ByteArray(0)
                uRowScratch = ByteArray(0)
                jpegOut = ByteArrayOutputStream(1024)
            }
        }
    }

    fun release() {
        stop()
        analysisExecutor.shutdown()
        encoderExecutor.shutdown()
    }

    companion object {
        const val MIN_ADAPTIVE_QUALITY = 35
        const val H264_CODEC_NAME = "H264"

        fun hasFlash(context: Context): Boolean {
            return context.packageManager.hasSystemFeature(PackageManager.FEATURE_CAMERA_FLASH)
        }
    }

    private fun ensureBuf(size: Int): ByteArray {
        if (nv21Buf.size < size) nv21Buf = ByteArray(size)
        return nv21Buf
    }

    private fun ensureWork(size: Int): ByteArray {
        if (workBuf.size < size) workBuf = ByteArray(size)
        return workBuf
    }

    private fun yuv420ToJpeg(
        image: ImageProxy,
        quality: Int,
        mirror: Boolean,
        rotationDegrees: Int
    ): Triple<ByteArray, Int, Int>? {
        if (image.format != ImageFormat.YUV_420_888) return null
        val width = image.width
        val height = image.height
        val need = width * height + (width / 2) * (height / 2) * 2
        val nv21 = ensureBuf(need)

        val yPlane = image.planes[0]
        val uPlane = image.planes[1]
        val vPlane = image.planes[2]
        val yBuffer = yPlane.buffer
        val uBuffer = uPlane.buffer
        val vBuffer = vPlane.buffer
        val yRowStride = yPlane.rowStride
        val yPixelStride = yPlane.pixelStride
        val uRowStride = uPlane.rowStride
        val vRowStride = vPlane.rowStride
        val uPixelStride = uPlane.pixelStride
        val vPixelStride = vPlane.pixelStride

        // Y plane
        var yPos = 0
        if (yPixelStride == 1 && yRowStride == width) {
            yBuffer.position(0)
            yBuffer.get(nv21, 0, width * height)
            yPos = width * height
        } else {
            for (row in 0 until height) {
                val rowStart = row * yRowStride
                if (yPixelStride == 1) {
                    yBuffer.position(rowStart)
                    yBuffer.get(nv21, yPos, width)
                    yPos += width
                } else {
                    for (col in 0 until width) {
                        nv21[yPos++] = yBuffer.get(rowStart + col * yPixelStride)
                    }
                }
            }
        }

        // NV21 chroma (VU interleaved). Bulk-copy each chroma row into JVM scratch arrays
        // to avoid per-pixel DirectByteBuffer JNI overhead (~5-10x faster than get(idx)).
        val chromaHeight = height / 2
        val chromaWidth = width / 2
        var offset = yPos
        if (vPixelStride == 2 && uPixelStride == 2 && chromaWidth > 0) {
            val rowBytes = (chromaWidth - 1) * 2 + 1
            if (vRowScratch.size < rowBytes) vRowScratch = ByteArray(rowBytes)
            if (uRowScratch.size < rowBytes) uRowScratch = ByteArray(rowBytes)
            for (row in 0 until chromaHeight) {
                val vRow = row * vRowStride
                val uRow = row * uRowStride
                vBuffer.position(vRow)
                vBuffer.get(vRowScratch, 0, rowBytes)
                uBuffer.position(uRow)
                uBuffer.get(uRowScratch, 0, rowBytes)
                var srcIdx = 0
                for (col in 0 until chromaWidth) {
                    nv21[offset++] = vRowScratch[srcIdx]
                    nv21[offset++] = uRowScratch[srcIdx]
                    srcIdx += 2
                }
            }
        } else if (vPixelStride == 1 && uPixelStride == 1 && chromaWidth > 0) {
            if (vRowScratch.size < chromaWidth) vRowScratch = ByteArray(chromaWidth)
            if (uRowScratch.size < chromaWidth) uRowScratch = ByteArray(chromaWidth)
            for (row in 0 until chromaHeight) {
                vBuffer.position(row * vRowStride)
                vBuffer.get(vRowScratch, 0, chromaWidth)
                uBuffer.position(row * uRowStride)
                uBuffer.get(uRowScratch, 0, chromaWidth)
                for (col in 0 until chromaWidth) {
                    nv21[offset++] = vRowScratch[col]
                    nv21[offset++] = uRowScratch[col]
                }
            }
        } else {
            for (row in 0 until chromaHeight) {
                for (col in 0 until chromaWidth) {
                    nv21[offset++] = vBuffer.get(row * vRowStride + col * vPixelStride)
                    nv21[offset++] = uBuffer.get(row * uRowStride + col * uPixelStride)
                }
            }
        }

        var outWidth = width
        var outHeight = height
        var pixels = nv21
        var pixelsLen = need
        val rotation = ((rotationDegrees % 360) + 360) % 360
        if (rotation != 0) {
            val scratch = ensureWork(need)
            val rotated = rotateNv21Into(pixels, scratch, width, height, rotation)
            pixels = rotated.first
            pixelsLen = rotated.second
            outWidth = rotated.third
            outHeight = rotated.fourth
        }
        if (mirror) {
            mirrorNv21InPlace(pixels, outWidth, outHeight)
        }

        jpegOut.reset()
        val yuvImage = YuvImage(
            // Avoid an extra full-frame copy when the scratch buffer is exact.
            if (pixelsLen == pixels.size) pixels else pixels.copyOf(pixelsLen),
            ImageFormat.NV21, outWidth, outHeight, null
        )
        yuvImage.compressToJpeg(Rect(0, 0, outWidth, outHeight), quality, jpegOut)
        // toByteArray copies; unavoidable, but jpegOut is reused across frames.
        return Triple(jpegOut.toByteArray(), outWidth, outHeight)
    }
}

/**
 * Block edge for the 90/270 transposes.
 *
 * Walking the source row by row writes the destination one byte per row, i.e. a
 * whole cache line per byte. Processing a square block keeps the same handful of
 * destination lines resident for the entire block instead.
 */
private const val ROTATE_TILE = 64

/** Rotate NV21 clockwise into a reusable [out] buffer (zero per-frame heap allocation). */
private fun rotateNv21Into(
    nv21: ByteArray,
    out: ByteArray,
    width: Int,
    height: Int,
    degrees: Int
): Quad<ByteArray, Int, Int, Int> {
    val usedLen = width * height + (width / 2) * (height / 2) * 2
    if (degrees == 0) return Quad(nv21, usedLen, width, height)
    val swap = degrees == 90 || degrees == 270
    val newW = if (swap) height else width
    val newH = if (swap) width else height
    val ySize = width * height

    when (degrees) {
        90 -> {
            var y0 = 0
            while (y0 < height) {
                val y1 = minOf(y0 + ROTATE_TILE, height)
                var x0 = 0
                while (x0 < width) {
                    val x1 = minOf(x0 + ROTATE_TILE, width)
                    for (y in y0 until y1) {
                        val srcRow = y * width
                        val dstCol = height - 1 - y
                        for (x in x0 until x1) {
                            out[x * newW + dstCol] = nv21[srcRow + x]
                        }
                    }
                    x0 = x1
                }
                y0 = y1
            }
        }
        180 -> {
            for (y in 0 until height) {
                val srcRow = y * width
                val dstRow = (height - 1 - y) * width
                for (x in 0 until width) {
                    out[dstRow + (width - 1 - x)] = nv21[srcRow + x]
                }
            }
        }
        270 -> {
            var y0 = 0
            while (y0 < height) {
                val y1 = minOf(y0 + ROTATE_TILE, height)
                var x0 = 0
                while (x0 < width) {
                    val x1 = minOf(x0 + ROTATE_TILE, width)
                    for (y in y0 until y1) {
                        val srcRow = y * width
                        val dstCol = y
                        for (x in x0 until x1) {
                            out[(width - 1 - x) * newW + dstCol] = nv21[srcRow + x]
                        }
                    }
                    x0 = x1
                }
                y0 = y1
            }
        }
    }

    val cW = width / 2
    val cH = height / 2
    val newYSize = newW * newH
    when (degrees) {
        90 -> {
            var y0 = 0
            while (y0 < cH) {
                val y1 = minOf(y0 + ROTATE_TILE, cH)
                var x0 = 0
                while (x0 < cW) {
                    val x1 = minOf(x0 + ROTATE_TILE, cW)
                    for (y in y0 until y1) {
                        val dstCol = cH - 1 - y
                        for (x in x0 until x1) {
                            val src = ySize + (y * cW + x) * 2
                            // Destination chroma row stride is newW/2 == cH, not cW.
                            val dst = newYSize + (x * cH + dstCol) * 2
                            out[dst] = nv21[src]
                            out[dst + 1] = nv21[src + 1]
                        }
                    }
                    x0 = x1
                }
                y0 = y1
            }
        }
        180 -> {
            for (y in 0 until cH) {
                val dstRow = (cH - 1 - y) * cW
                for (x in 0 until cW) {
                    val src = ySize + (y * cW + x) * 2
                    val dst = newYSize + (dstRow + (cW - 1 - x)) * 2
                    out[dst] = nv21[src]
                    out[dst + 1] = nv21[src + 1]
                }
            }
        }
        270 -> {
            var y0 = 0
            while (y0 < cH) {
                val y1 = minOf(y0 + ROTATE_TILE, cH)
                var x0 = 0
                while (x0 < cW) {
                    val x1 = minOf(x0 + ROTATE_TILE, cW)
                    for (y in y0 until y1) {
                        val dstCol = y
                        for (x in x0 until x1) {
                            val src = ySize + (y * cW + x) * 2
                            // Destination chroma row stride is newW/2 == cH, not cW.
                            val dst = newYSize + ((cW - 1 - x) * cH + dstCol) * 2
                            out[dst] = nv21[src]
                            out[dst + 1] = nv21[src + 1]
                        }
                    }
                    x0 = x1
                }
                y0 = y1
            }
        }
    }
    return Quad(out, usedLen, newW, newH)
}

/** Horizontal mirror of NV21 in place. */
private fun mirrorNv21InPlace(nv21: ByteArray, width: Int, height: Int) {
    for (y in 0 until height) {
        val row = y * width
        var left = 0
        var right = width - 1
        while (left < right) {
            val tmp = nv21[row + left]
            nv21[row + left] = nv21[row + right]
            nv21[row + right] = tmp
            left++
            right--
        }
    }
    val ySize = width * height
    val cW = width / 2
    val cH = height / 2
    for (y in 0 until cH) {
        val row = y * cW
        var left = 0
        var right = cW - 1
        while (left < right) {
            val li = ySize + (row + left) * 2
            val ri = ySize + (row + right) * 2
            var tmp = nv21[li]
            nv21[li] = nv21[ri]
            nv21[ri] = tmp
            tmp = nv21[li + 1]
            nv21[li + 1] = nv21[ri + 1]
            nv21[ri + 1] = tmp
            left++
            right--
        }
    }
}

private data class Quad<A, B, C, D>(val first: A, val second: B, val third: C, val fourth: D)
