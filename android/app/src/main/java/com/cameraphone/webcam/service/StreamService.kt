package com.cameraphone.webcam.service

import android.app.Notification
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import com.cameraphone.webcam.MainActivity
import com.cameraphone.webcam.R
import com.cameraphone.webcam.WebcamApp
import com.cameraphone.webcam.camera.CameraSession
import com.cameraphone.webcam.data.SettingsRepository
import com.cameraphone.webcam.data.StreamSettings
import com.cameraphone.webcam.net.StartStreamRequest
import com.cameraphone.webcam.net.StreamServer
import com.cameraphone.webcam.net.StreamServerListener
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.net.Inet4Address
import java.net.NetworkInterface

data class ServiceState(
    val serverRunning: Boolean = false,
    val streaming: Boolean = false,
    val port: Int = 8888,
    val clientAddress: String? = null,
    val localIps: List<String> = emptyList(),
    val measuredFps: Int = 0,
    val statusMessage: String = "未启动",
    val lastRequest: StartStreamRequest? = null,
    val wifiPin: String = ""
)

class StreamService : Service(), StreamServerListener {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val settingsRepository: SettingsRepository
        get() = (application as WebcamApp).settingsRepository

    private var server: StreamServer? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var currentSettings: StreamSettings? = null
    private var h264FallbackUsed = false
    @Volatile private var suppressNextSettingsRebind = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        instance = this
        // Settings must apply as soon as they change — not only on the next PC connect.
        scope.launch {
            settingsRepository.settingsFlow.collect { s ->
                val previous = currentSettings
                currentSettings = s
                applyKeepAwake(s.keepScreenOn)
                CameraSession.setAutoAdapt(s.autoAdapt)
                if (previous != null && _state.value.streaming) {
                    maybeRebindCameraForSettings(previous, s)
                }
            }
        }
    }

    private fun applyKeepAwake(enabled: Boolean) {
        if (enabled) {
            acquireWakeLockIfNeeded()
        } else {
            releaseWakeLock()
        }
    }

    /**
     * Rebind the camera and notify the desktop client when a phone-side setting
     * changes while streaming. Supports live changes of resolution, FPS, bitrate,
     * codec, camera facing, mirror, JPEG quality, and flash.
     */
    private fun maybeRebindCameraForSettings(prev: StreamSettings, next: StreamSettings) {
        if (suppressNextSettingsRebind) {
            suppressNextSettingsRebind = false
            return
        }
        val base = _state.value.lastRequest ?: return
        val matchesActive =
            base.width == next.width &&
                base.height == next.height &&
                base.fps == next.fps &&
                base.bitrateKbps == next.bitrateKbps &&
                base.jpegQuality == next.jpegQuality &&
                base.camera.equals(next.camera.name, true) &&
                base.mirror == next.mirror &&
                base.flash == next.flash &&
                base.codec.equals(next.codec, true)
        if (matchesActive) return

        val flashOnly = prev.flash != next.flash &&
            prev.camera == next.camera &&
            prev.mirror == next.mirror &&
            prev.codec.equals(next.codec, true) &&
            prev.width == next.width &&
            prev.height == next.height &&
            prev.fps == next.fps &&
            prev.bitrateKbps == next.bitrateKbps &&
            prev.jpegQuality == next.jpegQuality

        val request = base.copy(
            camera = next.camera.name,
            mirror = next.mirror,
            flash = next.flash,
            codec = next.codec,
            width = next.width,
            height = next.height,
            fps = next.fps,
            jpegQuality = next.jpegQuality,
            bitrateKbps = next.bitrateKbps
        )
        _state.update { it.copy(lastRequest = request) }

        // Push updated settings back to desktop so UI stays in sync both ways.
        server?.sendSettings(
            com.cameraphone.webcam.net.Protocol.settingsToJson(
                width = next.width,
                height = next.height,
                fps = next.fps,
                camera = next.camera.name,
                jpegQuality = next.jpegQuality,
                mirror = next.mirror,
                flash = next.flash,
                port = next.port,
                autoAdapt = next.autoAdapt,
                codec = next.codec,
                bitrateKbps = next.bitrateKbps
            )
        )

        if (flashOnly) {
            CameraSession.setFlash(next.flash)
            return
        }

        val owner = lifecycleOwnerProvider?.invoke() ?: MainActivityLifecycleOwner.current ?: return
        _state.update {
            it.copy(
                statusMessage = "已应用手机设置 ${request.width}x${request.height}@${request.fps} ${request.codec}"
            )
        }
        startCamera(request, owner)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> {
                startAsForeground()
                scope.launch {
                    val settings = settingsRepository.current()
                    currentSettings = settings
                    startServer(settings)
                }
            }
            ACTION_STOP -> {
                stopEverything()
                stopSelf()
            }
        }
        return START_STICKY
    }

    private fun startAsForeground() {
        val pending = PendingIntent.getActivity(
            this, 0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val notification: Notification = NotificationCompat.Builder(this, WebcamApp.CHANNEL_ID)
            .setContentTitle(getString(R.string.notification_title))
            .setContentText(getString(R.string.notification_streaming))
            .setSmallIcon(R.drawable.ic_notification)
            .setContentIntent(pending)
            .setOngoing(true)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .build()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    private fun startServer(settings: StreamSettings) {
        stopServerOnly()
        val labels = listOf(
            "BACK" to "后置摄像头",
            "FRONT" to "前置摄像头"
        )
        val srv = StreamServer(
            port = settings.port,
            deviceName = Build.MODEL ?: "Android",
            cameraLabels = labels,
            listener = this
        ).also {
            it.settingsJsonProvider = {
                val s = currentSettings ?: settings
                com.cameraphone.webcam.net.Protocol.settingsToJson(
                    width = s.width,
                    height = s.height,
                    fps = s.fps,
                    camera = s.camera.name,
                    jpegQuality = s.jpegQuality,
                    mirror = s.mirror,
                    flash = s.flash,
                    port = s.port,
                    autoAdapt = s.autoAdapt,
                    codec = s.codec,
                    bitrateKbps = s.bitrateKbps
                )
            }
        }
        server = srv
        val ips = collectLocalIps()
        _state.update {
            it.copy(
                serverRunning = true,
                streaming = false,
                port = settings.port,
                localIps = ips,
                wifiPin = srv.pairingPin,
                statusMessage = "等待电脑连接（端口 ${settings.port}）"
            )
        }
        srv.start()
    }

    override fun onClientConnected(remote: String) {
        _state.update {
            it.copy(
                clientAddress = remote,
                statusMessage = "已连接 $remote，等待开始推流"
            )
        }
    }

    override fun onClientDisconnected() {
        stopCameraOnly()
        _state.update {
            it.copy(
                clientAddress = null,
                streaming = false,
                measuredFps = 0,
                statusMessage = "电脑已断开，等待重新连接"
            )
        }
    }

    override fun onStartStream(request: StartStreamRequest) {
        h264FallbackUsed = false
        val controller = CameraSession.ensure(this)
        if (!controller.hasCameraPermission()) {
            server?.rejectStream("相机权限未授予，请在系统设置中允许 CameraPhone 使用相机")
            _state.update { it.copy(statusMessage = "相机权限未授予") }
            return
        }
        val owner = lifecycleOwnerProvider?.invoke() ?: MainActivityLifecycleOwner.current
        if (owner == null) {
            server?.rejectStream("无可用界面生命周期，请保持应用在前台")
            _state.update { it.copy(statusMessage = "无可用界面生命周期") }
            return
        }
        server?.beginStreaming(request.width, request.height, request.fps, request.codec)
        _state.update {
            it.copy(
                streaming = true,
                lastRequest = request,
                statusMessage = "推流中 ${request.width}x${request.height}@${request.fps} ${request.codec}"
            )
        }
        scope.launch {
            val synced = settingsRepository.current().copy(
                width = request.width,
                height = request.height,
                fps = request.fps.coerceIn(1, 60),
                camera = if (request.camera.equals("FRONT", true)) {
                    com.cameraphone.webcam.data.CameraFacing.FRONT
                } else {
                    com.cameraphone.webcam.data.CameraFacing.BACK
                },
                jpegQuality = request.jpegQuality.coerceIn(30, 95),
                mirror = request.mirror,
                flash = request.flash,
                codec = normalizeCodec(request.codec),
                bitrateKbps = request.bitrateKbps.coerceIn(1500, 50000)
            )
            suppressNextSettingsRebind = true
            settingsRepository.update { synced }
            currentSettings = synced
            applyKeepAwake(synced.keepScreenOn)
        }
        startCamera(request, owner)
    }

    override fun onStopStream() {
        stopCameraOnly()
        _state.update {
            it.copy(
                streaming = false,
                measuredFps = 0,
                statusMessage = "已停止推流，等待指令"
            )
        }
        releaseWakeLock()
    }

    override fun onNeedKeyFrame() {
        CameraSession.requestKeyFrame()
    }

    override fun onLog(message: String) {
        _state.update { it.copy(statusMessage = message) }
    }

    override fun onRemoteSettings(json: JSONObject) {
        scope.launch {
            val prev = settingsRepository.current()
            val next = prev.copy(
                width = json.optInt("width", prev.width),
                height = json.optInt("height", prev.height),
                fps = json.optInt("fps", prev.fps).coerceIn(1, 60),
                camera = if (json.optString("camera", prev.camera.name).equals("FRONT", true)) {
                    com.cameraphone.webcam.data.CameraFacing.FRONT
                } else {
                    com.cameraphone.webcam.data.CameraFacing.BACK
                },
                jpegQuality = json.optInt("jpeg_quality", prev.jpegQuality).coerceIn(30, 95),
                mirror = json.optBoolean("mirror", prev.mirror),
                flash = json.optBoolean("flash", prev.flash),
                autoAdapt = json.optBoolean("auto_adapt", prev.autoAdapt),
                codec = normalizeCodec(json.optString("codec", prev.codec)),
                bitrateKbps = json.optInt("bitrate_kbps", prev.bitrateKbps).coerceIn(300, 50000)
            )
            suppressNextSettingsRebind = true
            settingsRepository.update { next }
            currentSettings = next
            CameraSession.setAutoAdapt(next.autoAdapt)
            onLog(
                "已同步电脑设置 ${next.width}x${next.height}@${next.fps} ${next.codec}"
            )
            if (_state.value.streaming) {
                val request = StartStreamRequest(
                    width = next.width,
                    height = next.height,
                    fps = next.fps,
                    camera = next.camera.name,
                    codec = next.codec,
                    jpegQuality = next.jpegQuality,
                    bitrateKbps = next.bitrateKbps,
                    flash = next.flash,
                    mirror = next.mirror
                )
                _state.update { it.copy(lastRequest = request) }
                val owner = lifecycleOwnerProvider?.invoke() ?: MainActivityLifecycleOwner.current
                if (owner != null) {
                    startCamera(request, owner)
                }
            }
        }
    }

    private fun startCamera(request: StartStreamRequest, owner: androidx.lifecycle.LifecycleOwner) {
        CameraSession.ensure(this)
        CameraSession.setAutoAdapt(currentSettings?.autoAdapt ?: true)
        CameraSession.setFrameSink { data, w, h, pts, codec, keyFrame ->
            server?.sendVideoFrame(pts, w, h, data, codec, keyFrame)
        }
        CameraSession.onFpsChanged = { fps ->
            _state.update { it.copy(measuredFps = fps) }
        }
        CameraSession.onStreamSize = { width, height ->
            // The camera can resolve a different size than requested; the client
            // scales its virtual camera to whatever we report here.
            server?.updateStreamSize(width, height)
            val current = _state.value.lastRequest
            if (current != null && (current.width != width || current.height != height)) {
                val corrected = current.copy(width = width, height = height)
                _state.update {
                    it.copy(
                        lastRequest = corrected,
                        statusMessage = "推流中 ${width}x${height}@${current.fps} ${current.codec}"
                    )
                }
            }
        }
        CameraSession.onCameraError = { message ->
            // A device without a usable AVC encoder should still stream: retry once
            // on the software MJPEG path instead of dropping the client.
            val canFallBack = request.codec.equals("H264", true) && !h264FallbackUsed
            if (canFallBack) {
                h264FallbackUsed = true
                onLog("硬件 H.264 失败（$message），已回退到 MJPEG")
                val softRequest = request.copy(codec = "MJPEG")
                currentSettings = currentSettings?.copy(codec = "MJPEG")
                scope.launch {
                    settingsRepository.update { it.copy(codec = "MJPEG") }
                }
                startCamera(softRequest, owner)
            } else {
                server?.sendError(message)
                _state.update {
                    it.copy(
                        streaming = false,
                        statusMessage = "相机错误: $message"
                    )
                }
            }
        }
        CameraSession.startStream(owner, request, currentSettings)
    }

    private fun stopCameraOnly() {
        CameraSession.stop()
    }

    private fun stopServerOnly() {
        server?.stop()
        server = null
    }

    private fun stopEverything() {
        stopCameraOnly()
        stopServerOnly()
        releaseWakeLock()
        _state.value = ServiceState(statusMessage = "已停止")
    }

    @Suppress("DEPRECATION")
    private fun acquireWakeLockIfNeeded() {
        val keep = currentSettings?.keepScreenOn ?: true
        if (!keep) return
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        if (wakeLock?.isHeld == true) return
        // PARTIAL keeps the CPU/camera alive while the display may still sleep.
        // The Activity applies FLAG_KEEP_SCREEN_ON for the visible UI; this lock
        // covers streaming after the user leaves the app.
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "CameraPhone:Stream").apply {
            setReferenceCounted(false)
            acquire(6 * 60 * 60 * 1000L)
        }
    }

    private fun releaseWakeLock() {
        runCatching { if (wakeLock?.isHeld == true) wakeLock?.release() }
        wakeLock = null
    }

    override fun onDestroy() {
        CameraSession.setFrameSink(null)
        CameraSession.onCameraError = null
        CameraSession.onFpsChanged = null
        CameraSession.onStreamSize = null
        stopEverything()
        scope.cancel()
        instance = null
        super.onDestroy()
    }

    companion object {
        const val ACTION_START = "com.cameraphone.webcam.START"
        const val ACTION_STOP = "com.cameraphone.webcam.STOP"
        private const val NOTIFICATION_ID = 42

        private val _state = MutableStateFlow(ServiceState())
        val state: StateFlow<ServiceState> = _state.asStateFlow()

        var instance: StreamService? = null
            private set

        var lifecycleOwnerProvider: (() -> androidx.lifecycle.LifecycleOwner?)? = null

        /** Only MJPEG and H264 are understood; anything else becomes H264. */
        fun normalizeCodec(raw: String): String =
            if (raw.equals("MJPEG", true)) "MJPEG" else "H264"

        fun collectLocalIps(): List<String> {
            val result = mutableListOf<String>()
            try {
                val interfaces = NetworkInterface.getNetworkInterfaces()
                for (nif in interfaces) {
                    if (!nif.isUp || nif.isLoopback) continue
                    val addrs = nif.inetAddresses
                    while (addrs.hasMoreElements()) {
                        val addr = addrs.nextElement()
                        if (addr is Inet4Address && !addr.isLoopbackAddress) {
                            result.add(addr.hostAddress ?: continue)
                        }
                    }
                }
            } catch (_: Exception) {
            }
            return result.distinct()
        }

        fun start(context: Context) {
            val intent = Intent(context, StreamService::class.java).setAction(ACTION_START)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            val intent = Intent(context, StreamService::class.java).setAction(ACTION_STOP)
            context.startService(intent)
        }
    }
}

/**
 * Weak holder so camera can bind to an active Activity lifecycle without leaking it.
 */
object MainActivityLifecycleOwner {
    @Volatile
    private var ref: java.lang.ref.WeakReference<androidx.lifecycle.LifecycleOwner>? = null

    var current: androidx.lifecycle.LifecycleOwner?
        get() = ref?.get()
        set(value) {
            ref = if (value == null) null else java.lang.ref.WeakReference(value)
        }
}
