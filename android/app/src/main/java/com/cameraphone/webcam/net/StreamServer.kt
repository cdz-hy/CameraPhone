package com.cameraphone.webcam.net

import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.IOException
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.ArrayDeque
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference

interface StreamServerListener {
    fun onClientConnected(remote: String)
    fun onClientDisconnected()
    fun onStartStream(request: StartStreamRequest)
    fun onStopStream()
    fun onLog(message: String)
    fun onRemoteSettings(json: JSONObject) {}
    /** The client lost frames and needs an IDR to rebuild its reference picture. */
    fun onNeedKeyFrame() {}
}

/**
 * Single-client TCP stream server. A new connection replaces the previous one.
 * Frames are queued asynchronously so encode never blocks on slow Wi-Fi.
 * Sends PING every [HEARTBEAT_INTERVAL_MS] and drops clients idle for [IDLE_TIMEOUT_MS].
 */
class StreamServer(
    private val port: Int,
    private val deviceName: String,
    private val cameraLabels: List<Pair<String, String>>,
    private val listener: StreamServerListener
) {
    private val tag = "StreamServer"
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var serverSocket: ServerSocket? = null
    private val running = AtomicBoolean(false)
    private val clientRef = AtomicReference<ClientSession?>(null)
    private val pinRandom = SecureRandom()
    val pairingPin: String = String.format(java.util.Locale.US, "%06d", pinRandom.nextInt(1_000_000))
    private val failedAuthAttempts = AtomicInteger(0)
    @Volatile private var authLockedUntilMs = 0L
    private val pendingAuthCount = AtomicInteger(0)

    /** Provider for current stream settings, sent to client after HELLO. */
    @Volatile
    var settingsJsonProvider: (() -> JSONObject)? = null

    /** Last values reported to the client, reused when only the size changes. */
    @Volatile
    private var statusFps = 30

    @Volatile
    private var statusCodec = "MJPEG"

    /** Last time an IDR was requested, so a congested link does not ask in a storm. */
    @Volatile
    private var lastKeyRequestMs = 0L

    private class PendingFrame(
        val ptsUs: Long,
        val width: Int,
        val height: Int,
        val codec: Int,
        val data: ByteArray,
        val enqueuedAtMs: Long = System.currentTimeMillis()
    )

    private class ClientSession(val socket: Socket) {
        val out = BufferedOutputStream(socket.getOutputStream(), FRAME_SEND_BUFFER)
        val input = BufferedInputStream(socket.getInputStream(), 64 * 1024)
        @Volatile var streaming = false
        @Volatile var helloDone = false
        val lastReceiveMs = AtomicLong(System.currentTimeMillis())
        val frameLock = Object()
        val frameQueue = ArrayDeque<PendingFrame>()
        /** Set after an overflow; every unit that is not an IDR is discarded. */
        var awaitingKey = false
        /** Access units thrown away, so a struggling link is visible rather than silent. */
        var droppedFrames = 0L
    }

    fun start() {
        if (running.getAndSet(true)) return
        scope.launch {
            try {
                val server = ServerSocket()
                server.reuseAddress = true
                server.bind(InetSocketAddress(port))
                serverSocket = server
                listener.onLog("服务器已启动，端口 $port")
                while (scope.isActive && running.get()) {
                    val socket = try {
                        server.accept()
                    } catch (e: IOException) {
                        if (running.get()) Log.w(tag, "accept failed", e)
                        break
                    }
                    handleClient(socket)
                }
            } catch (e: Exception) {
                Log.e(tag, "server error", e)
                listener.onLog("服务器异常: ${e.message}")
            } finally {
                running.set(false)
                closeQuietly()
            }
        }
    }

    private fun handleClient(socket: Socket) {
        if (pendingAuthCount.incrementAndGet() > MAX_PENDING_AUTH) {
            pendingAuthCount.decrementAndGet()
            runCatching { socket.close() }
            return
        }
        scope.launch(Dispatchers.IO) {
            var authSlotReleased = false
            fun releaseAuthSlot() {
                if (!authSlotReleased) {
                    authSlotReleased = true
                    pendingAuthCount.decrementAndGet()
                }
            }
            var promotedSession: ClientSession? = null
            try {
                socket.tcpNoDelay = true
                socket.keepAlive = true
                socket.soTimeout = HANDSHAKE_TIMEOUT_MS
                try {
                    socket.sendBufferSize = SEND_BUFFER_BYTES
                    socket.receiveBufferSize = 256 * 1024
                } catch (_: Exception) {
                }
                val session = ClientSession(socket)
                val firstMsg = Protocol.readMessage(session.input)
                session.lastReceiveMs.set(System.currentTimeMillis())
                if (firstMsg.type != Protocol.TYPE_HELLO) {
                    listener.onLog("拒绝未握手的请求 (${socket.inetAddress?.hostAddress})")
                    runCatching { socket.close() }
                    return@launch
                }
                val isLoopback = socket.inetAddress?.isLoopbackAddress == true
                if (!isLoopback) {
                    val now = System.currentTimeMillis()
                    if (now < authLockedUntilMs) {
                        runCatching {
                            Protocol.writeMessage(
                                session.out,
                                Protocol.TYPE_ERROR,
                                Protocol.errorPayload("Wi-Fi 配对失败次数过多，请稍后再试")
                            )
                            socket.close()
                        }
                        listener.onLog("拒绝过频连接 (${socket.inetAddress?.hostAddress})")
                        return@launch
                    }
                    val json = runCatching { JSONObject(Protocol.readUtf8(firstMsg.payload)) }.getOrNull()
                    val providedPin = json?.optString("pin", "")?.trim() ?: ""
                    val expectedBytes = pairingPin.toByteArray(Charsets.UTF_8)
                    val providedBytes = providedPin.toByteArray(Charsets.UTF_8)
                    if (!MessageDigest.isEqual(providedBytes, expectedBytes)) {
                        val fails = failedAuthAttempts.incrementAndGet()
                        if (fails >= MAX_AUTH_FAILURES) {
                            authLockedUntilMs = System.currentTimeMillis() + AUTH_LOCKOUT_MS
                            failedAuthAttempts.set(0)
                        }
                        runCatching {
                            Protocol.writeMessage(
                                session.out,
                                Protocol.TYPE_ERROR,
                                Protocol.errorPayload("Wi-Fi 配对码错误，请在手机端首页查看 6 位配对码")
                            )
                            socket.close()
                        }
                        listener.onLog("Wi-Fi 配对码校验失败 (${socket.inetAddress?.hostAddress})")
                        return@launch
                    }
                    failedAuthAttempts.set(0)
                }
                releaseAuthSlot()
                runCatching { socket.soTimeout = SOCKET_READ_TIMEOUT_MS }
                session.helloDone = true
                promoteClient(session)
                promotedSession = session
                val remote = "${socket.inetAddress?.hostAddress}:${socket.port}"
                listener.onClientConnected(remote)
                listener.onLog("客户端已连接: $remote")
                handleMessage(session, firstMsg)
                scope.launch { startHeartbeat(session) }
                scope.launch { startFrameSender(session) }
                while (scope.isActive && running.get() && !session.socket.isClosed) {
                    val msg = Protocol.readMessage(session.input)
                    session.lastReceiveMs.set(System.currentTimeMillis())
                    handleMessage(session, msg)
                }
            } catch (e: Exception) {
                if (promotedSession != null && running.get()) {
                    listener.onLog("连接断开: ${e.message ?: e.javaClass.simpleName}")
                }
            } finally {
                releaseAuthSlot()
                val ps = promotedSession
                if (ps != null) {
                    synchronized(ps.frameLock) {
                        ps.frameQueue.clear()
                        ps.frameLock.notifyAll()
                    }
                    if (clientRef.compareAndSet(ps, null)) {
                        runCatching { ps.socket.close() }
                        listener.onStopStream()
                        listener.onClientDisconnected()
                    }
                } else {
                    runCatching { socket.close() }
                }
            }
        }
    }

    private fun promoteClient(newSession: ClientSession) {
        clientRef.getAndSet(newSession)?.let { old ->
            old.streaming = false
            synchronized(old.frameLock) {
                old.frameQueue.clear()
                old.frameLock.notifyAll()
            }
            runCatching { old.socket.close() }
            listener.onClientDisconnected()
        }
    }

    private suspend fun startHeartbeat(session: ClientSession) {
        val pingPayload = ByteArray(8)
        // Wait until HELLO so handshake is not interleaved with PING.
        var waited = 0
        while (scope.isActive && !session.helloDone && waited < 50) {
            delay(100)
            waited++
        }
        while (scope.isActive && running.get() && !session.socket.isClosed &&
            clientRef.get() === session
        ) {
            delay(HEARTBEAT_INTERVAL_MS)
            if (clientRef.get() !== session) break
            val idleMs = System.currentTimeMillis() - session.lastReceiveMs.get()
            if (idleMs > IDLE_TIMEOUT_MS) {
                Log.w(tag, "client idle ${idleMs}ms, closing")
                listener.onLog("客户端空闲超时，已断开")
                runCatching { session.socket.close() }
                break
            }
            try {
                val now = System.currentTimeMillis()
                for (i in 7 downTo 0) {
                    pingPayload[i] = (now ushr (8 * (7 - i))).toByte()
                }
                Protocol.writeMessage(session.out, Protocol.TYPE_PING, pingPayload)
            } catch (e: Exception) {
                Log.w(tag, "heartbeat send failed", e)
                break
            }
        }
    }

    private suspend fun startFrameSender(session: ClientSession) {
        while (scope.isActive && running.get() && !session.socket.isClosed &&
            clientRef.get() === session
        ) {
            val frame = synchronized(session.frameLock) {
                while (session.frameQueue.isEmpty() &&
                    scope.isActive && running.get() &&
                    !session.socket.isClosed && clientRef.get() === session
                ) {
                    session.frameLock.wait(50)
                }
                session.frameQueue.pollFirst()
            } ?: continue
            if (!session.streaming || clientRef.get() !== session) continue
            // Never transmit stale MJPEG frames that sat queued during a Wi-Fi stall.
            if (frame.codec != Protocol.CODEC_H264 &&
                System.currentTimeMillis() - frame.enqueuedAtMs > MJPEG_MAX_AGE_MS
            ) {
                session.droppedFrames++
                continue
            }
            try {
                // Zero-copy write + immediate flush so every frame hits the wire with minimal latency.
                Protocol.writeVideoFrame(
                    session.out,
                    frame.ptsUs,
                    frame.width,
                    frame.height,
                    frame.codec,
                    frame.data,
                    flush = true
                )
            } catch (e: Exception) {
                Log.w(tag, "send frame failed", e)
                break
            }
        }
    }

    private fun handleMessage(session: ClientSession, msg: Protocol.Message) {
        if (!session.helloDone && msg.type != Protocol.TYPE_HELLO &&
            msg.type != Protocol.TYPE_PING && msg.type != Protocol.TYPE_PONG
        ) {
            return
        }
        when (msg.type) {
            Protocol.TYPE_HELLO -> {
                try {
                    val ack = Protocol.helloAckJson(deviceName, cameraLabels)
                    Protocol.writeJson(session.out, Protocol.TYPE_HELLO_ACK, ack)
                    session.helloDone = true
                    settingsJsonProvider?.invoke()?.let { settings ->
                        Protocol.writeJson(session.out, Protocol.TYPE_SETTINGS, settings)
                    }
                } catch (e: Exception) {
                    Log.w(tag, "hello reply failed", e)
                }
            }
            Protocol.TYPE_START_STREAM -> {
                try {
                    val json = JSONObject(Protocol.readUtf8(msg.payload))
                    val request = Protocol.payloadToStream(json)
                    listener.onStartStream(request)
                } catch (e: Exception) {
                    Log.e(tag, "start stream parse failed", e)
                    rejectStream("参数解析失败: ${e.message}")
                }
            }
            Protocol.TYPE_STOP_STREAM -> {
                session.streaming = false
                synchronized(session.frameLock) { session.frameQueue.clear() }
                Protocol.writeJson(
                    session.out,
                    Protocol.TYPE_STREAM_STATUS,
                    JSONObject().put("ok", true).put("stopped", true)
                )
                listener.onStopStream()
            }
            Protocol.TYPE_SETTINGS -> {
                try {
                    val json = JSONObject(Protocol.readUtf8(msg.payload))
                    listener.onRemoteSettings(json)
                } catch (e: Exception) {
                    Log.w(tag, "settings parse failed", e)
                }
            }
            Protocol.TYPE_REQUEST_KEYFRAME -> {
                listener.onNeedKeyFrame()
            }
            Protocol.TYPE_PING -> {
                Protocol.writeMessage(session.out, Protocol.TYPE_PONG, msg.payload)
            }
            Protocol.TYPE_PONG -> {
                // heartbeat reply
            }
            else -> {
                Log.d(tag, "ignore type=${msg.type}")
            }
        }
    }

    /** Mark streaming active and send positive STREAM_STATUS to the client. */
    fun beginStreaming(width: Int, height: Int, fps: Int, codec: String = "MJPEG") {
        val session = clientRef.get() ?: return
        session.streaming = true
        synchronized(session.frameLock) { session.frameQueue.clear() }
        statusFps = fps
        statusCodec = codec
        val isH264 = codec.equals("H264", ignoreCase = true)
        scope.launch(Dispatchers.IO) {
            runCatching {
                session.socket.sendBufferSize = if (isH264) SEND_BUFFER_BYTES else MJPEG_SEND_BUFFER_BYTES
            }
            try {
                Protocol.writeJson(
                    session.out,
                    Protocol.TYPE_STREAM_STATUS,
                    Protocol.streamStatusOk(width, height, fps, codec)
                )
            } catch (e: Exception) {
                Log.w(tag, "beginStreaming write failed", e)
            }
        }
    }

    /**
     * Correct the client's idea of the stream size. The camera resolves a size of
     * its own (rotation swaps the axes, [pickClosestSize] substitutes a near
     * match), so the requested dimensions are only a hint.
     */
    fun updateStreamSize(width: Int, height: Int) {
        val session = clientRef.get() ?: return
        if (!session.streaming) return
        scope.launch(Dispatchers.IO) {
            try {
                Protocol.writeJson(
                    session.out,
                    Protocol.TYPE_STREAM_STATUS,
                    Protocol.streamStatusOk(width, height, statusFps, statusCodec)
                )
            } catch (e: Exception) {
                Log.w(tag, "updateStreamSize write failed", e)
            }
        }
    }

    /** Reject START_STREAM with STREAM_STATUS {ok:false,error}. */
    fun rejectStream(error: String) {
        val session = clientRef.get() ?: return
        session.streaming = false
        scope.launch(Dispatchers.IO) {
            try {
                Protocol.writeJson(
                    session.out,
                    Protocol.TYPE_STREAM_STATUS,
                    Protocol.streamStatusError(error)
                )
            } catch (e: Exception) {
                Log.w(tag, "rejectStream write failed", e)
            }
        }
    }

    /** Push an ERROR message (e.g. async camera bind failure after ok). */
    fun sendError(message: String) {
        val session = clientRef.get() ?: return
        session.streaming = false
        scope.launch(Dispatchers.IO) {
            try {
                Protocol.writeMessage(session.out, Protocol.TYPE_ERROR, Protocol.errorPayload(message))
            } catch (e: Exception) {
                Log.w(tag, "sendError failed", e)
            }
        }
    }

    fun sendSettings(json: JSONObject) {
        val session = clientRef.get() ?: return
        scope.launch(Dispatchers.IO) {
            try {
                Protocol.writeJson(session.out, Protocol.TYPE_SETTINGS, json)
            } catch (e: Exception) {
                Log.w(tag, "sendSettings failed", e)
            }
        }
    }

    /**
     * Enqueue a frame for the async sender.
     *
     * An H.264 access unit is not independently decodable: every later P-frame in
     * the GOP references the ones before it. So deleting one is not the same as
     * losing a frame -- the picture smears into blocks until the next IDR, which
     * with a 1s GOP is a full second of it. Dropping the *oldest* unit on
     * overflow is the worst choice available, because the oldest unit in the
     * queue is usually the IDR the queued P-frames all depend on.
     *
     * An overflow therefore throws the whole backlog away and waits for an IDR,
     * which is what the desktop decoder already does with its own queue. MJPEG
     * frames are self-contained, so for those keeping the newest is still right.
     *
     * @param keyFrame true when this unit decodes without any earlier one.
     */
    fun sendVideoFrame(
        ptsUs: Long,
        width: Int,
        height: Int,
        data: ByteArray,
        codec: Int = Protocol.CODEC_MJPEG,
        keyFrame: Boolean = true
    ) {
        val session = clientRef.get() ?: return
        if (!session.streaming) return
        val frame = PendingFrame(ptsUs, width, height, codec, data)
        if (enqueue(session, frame, codec, keyFrame)) requestKeyFrame(session)
    }

    /** @return true when units were discarded and the client needs a fresh IDR. */
    private fun enqueue(
        session: ClientSession,
        frame: PendingFrame,
        codec: Int,
        keyFrame: Boolean
    ): Boolean {
        synchronized(session.frameLock) {
            if (codec != Protocol.CODEC_H264) {
                // MJPEG frames are 100% independent: keep ONLY the single freshest
                // unsent frame so sender-side queue latency can never accumulate.
                while (session.frameQueue.isNotEmpty()) {
                    session.frameQueue.pollFirst()
                    session.droppedFrames++
                }
                session.frameQueue.addLast(frame)
                session.frameLock.notifyAll()
                return false
            }

            val overflow = session.frameQueue.size >= MAX_PENDING_FRAMES
            if (overflow) session.frameQueue.clear()

            if ((overflow || session.awaitingKey) && !keyFrame) {
                // Nothing here is decodable without a reference that is now gone,
                // so forwarding it is worse than sending nothing at all.
                val startedWaiting = !session.awaitingKey
                session.awaitingKey = true
                session.droppedFrames++
                session.frameLock.notifyAll()
                return startedWaiting
            }

            // An IDR is a valid restart point, so it ends the wait either way.
            session.awaitingKey = false
            session.frameQueue.addLast(frame)
            session.frameLock.notifyAll()
            return false
        }
    }

    /**
     * Ask the encoder for an IDR now.
     *
     * Rate-limited: under sustained congestion every overflow would otherwise ask
     * again, and an IDR is the largest frame in the GOP -- a request storm would
     * deepen the congestion it is meant to fix.
     */
    private fun requestKeyFrame(session: ClientSession) {
        val now = System.currentTimeMillis()
        if (now - lastKeyRequestMs < KEY_REQUEST_MIN_INTERVAL_MS) return
        lastKeyRequestMs = now
        Log.w(tag, "backlog dropped (${session.droppedFrames} units so far), requesting IDR")
        listener.onLog("网络跟不上，已丢弃积压并请求关键帧")
        listener.onNeedKeyFrame()
    }

    fun hasStreamingClient(): Boolean = clientRef.get()?.streaming == true

    fun stop() {
        running.set(false)
        clientRef.getAndSet(null)?.let { session ->
            synchronized(session.frameLock) {
                session.frameQueue.clear()
                session.frameLock.notifyAll()
            }
            listener.onStopStream()
            runCatching { session.socket.close() }
        }
        closeQuietly()
        scope.cancel()
        listener.onLog("服务器已停止")
    }

    private fun closeQuietly() {
        runCatching { serverSocket?.close() }
        serverSocket = null
    }

    companion object {
        const val HEARTBEAT_INTERVAL_MS = 3_000L
        const val IDLE_TIMEOUT_MS = 10_000L
        /**
         * How many access units may be in flight before the backlog is thrown
         * away and the stream restarts at an IDR. Dropping a reference AU freezes
         * the decoder until the next keyframe and smears every P-frame that
         * follows it, so an overflow never deletes one unit from the middle.
         */
        const val MAX_PENDING_FRAMES = 4

        /**
         * Sized to absorb a single 1080p60 IDR (~150-240KB) without blocking write(),
         * while still capping kernel send buffering (~100ms at 20Mbps) to prevent latency buildup.
         */
        const val SEND_BUFFER_BYTES = 256 * 1024
        /** Smaller TCP send buffer for MJPEG so the kernel cannot hoard dozens of old JPEGs. */
        const val MJPEG_SEND_BUFFER_BYTES = 64 * 1024
        const val FRAME_SEND_BUFFER = 256 * 1024
        /** Drop any queued MJPEG frame older than 150ms before writing to socket. */
        const val MJPEG_MAX_AGE_MS = 150L

        /** An IDR is the largest frame in the GOP, so never ask in a storm. */
        const val KEY_REQUEST_MIN_INTERVAL_MS = 1_000L
        const val HANDSHAKE_TIMEOUT_MS = 6_000
        const val SOCKET_READ_TIMEOUT_MS = 12_000
        const val MAX_PENDING_AUTH = 4
        const val MAX_AUTH_FAILURES = 5
        const val AUTH_LOCKOUT_MS = 30_000L
    }
}
