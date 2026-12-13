package com.cameraphone.webcam.camera

import android.content.Context
import androidx.camera.view.PreviewView
import androidx.lifecycle.LifecycleOwner
import com.cameraphone.webcam.data.StreamSettings
import com.cameraphone.webcam.net.StartStreamRequest

/**
 * Shared camera session so UI preview and stream service use one controller.
 * Frame delivery is routed through a replaceable sink so UI ensure() cannot
 * clobber the stream service callback.
 */
object CameraSession {
    @Volatile
    private var controller: CameraController? = null

    @Volatile
    private var previewView: PreviewView? = null

    @Volatile
    private var frameSink: ((ByteArray, Int, Int, Long, Int, Boolean) -> Unit)? = null

    @Volatile
    private var fpsSink: ((Int) -> Unit)? = null

    @Volatile
    private var errorSink: ((String) -> Unit)? = null

    @Volatile
    private var sizeSink: ((Int, Int) -> Unit)? = null

    var onFpsChanged: ((Int) -> Unit)?
        get() = fpsSink
        set(value) {
            fpsSink = value
        }

    var onCameraError: ((String) -> Unit)?
        get() = errorSink
        set(value) {
            errorSink = value
        }

    /** Resolved output size, which can differ from the requested one. */
    var onStreamSize: ((Int, Int) -> Unit)?
        get() = sizeSink
        set(value) {
            sizeSink = value
        }

    @Synchronized
    fun ensure(context: Context): CameraController {
        val existing = controller
        if (existing != null) {
            return existing
        }
        val created = CameraController(
            context.applicationContext
        ) { data, width, height, ptsUs, codec, keyFrame ->
            frameSink?.invoke(data, width, height, ptsUs, codec, keyFrame)
        }
        created.onFpsChanged = { fps -> fpsSink?.invoke(fps) }
        created.onError = { message -> errorSink?.invoke(message) }
        created.onStreamSize = { width, height -> sizeSink?.invoke(width, height) }
        controller = created
        previewView?.let { created.attachPreview(it) }
        return created
    }

    fun setFrameSink(sink: ((ByteArray, Int, Int, Long, Int, Boolean) -> Unit)?) {
        frameSink = sink
    }

    @Synchronized
    fun setPreviewEnabled(enabled: Boolean) {
        controller?.setPreviewEnabled(enabled)
    }

    @Synchronized
    fun setAutoAdapt(enabled: Boolean) {
        controller?.setAutoAdapt(enabled)
    }

    @Synchronized
    fun setFlash(enabled: Boolean) {
        controller?.setFlash(enabled)
    }

    @Synchronized
    fun get(): CameraController? = controller

    @Synchronized
    fun attachPreview(view: PreviewView) {
        previewView = view
        controller?.attachPreview(view)
    }

    @Synchronized
    fun detachPreview(view: PreviewView? = null) {
        if (view == null || previewView === view) {
            previewView = null
        }
        controller?.detachPreview(view)
    }

    @Synchronized
    fun startPreview(lifecycleOwner: LifecycleOwner, settings: StreamSettings) {
        val c = controller ?: return
        c.start(lifecycleOwner, null, settings)
    }

    @Synchronized
    fun startStream(lifecycleOwner: LifecycleOwner, request: StartStreamRequest, settings: StreamSettings?) {
        val c = controller ?: return
        c.start(lifecycleOwner, request, settings)
    }

    @Synchronized
    fun requestKeyFrame() {
        controller?.requestKeyFrame()
    }

    @Synchronized
    fun stop() {
        controller?.stop()
    }

    @Synchronized
    fun release() {
        controller?.release()
        controller = null
    }
}
