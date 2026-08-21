package com.cameraphone.webcam.net

import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

object Protocol {
    const val MAGIC_0 = 0x43.toByte() // C
    const val MAGIC_1 = 0x50.toByte() // P
    const val MAGIC_2 = 0x48.toByte() // H
    const val MAGIC_3 = 0x53.toByte() // S
    const val VERSION = 1

    const val TYPE_HELLO = 0x01
    const val TYPE_HELLO_ACK = 0x02
    const val TYPE_START_STREAM = 0x10
    const val TYPE_STOP_STREAM = 0x11
    const val TYPE_STREAM_STATUS = 0x12
    // Client -> phone: emit an IDR now. Sent when the desktop's decoder had to
    // skip units, so it gets a clean reference instead of waiting out the GOP.
    const val TYPE_REQUEST_KEYFRAME = 0x13
    const val TYPE_VIDEO_FRAME = 0x20
    const val TYPE_PING = 0x30
    const val TYPE_PONG = 0x31
    const val TYPE_ERROR = 0x40
    const val TYPE_LOG = 0x50
    const val TYPE_SETTINGS = 0x60

    const val CODEC_MJPEG = 0x00
    const val CODEC_H264 = 0x01

    data class Message(val type: Int, val payload: ByteArray) {
        override fun equals(other: Any?): Boolean {
            if (this === other) return true
            if (other !is Message) return false
            return type == other.type && payload.contentEquals(other.payload)
        }

        override fun hashCode(): Int = 31 * type + payload.contentHashCode()
    }

    fun writeMessage(out: OutputStream, type: Int, payload: ByteArray, flush: Boolean = true) {
        val header = ByteArray(9)
        header[0] = MAGIC_0
        header[1] = MAGIC_1
        header[2] = MAGIC_2
        header[3] = MAGIC_3
        header[4] = type.toByte()
        header[5] = ((payload.size ushr 24) and 0xFF).toByte()
        header[6] = ((payload.size ushr 16) and 0xFF).toByte()
        header[7] = ((payload.size ushr 8) and 0xFF).toByte()
        header[8] = (payload.size and 0xFF).toByte()
        synchronized(out) {
            out.write(header)
            if (payload.isNotEmpty()) out.write(payload)
            if (flush) out.flush()
        }
    }

    fun writeJson(out: OutputStream, type: Int, json: JSONObject) {
        writeMessage(out, type, json.toString().toByteArray(Charsets.UTF_8))
    }

    fun readMessage(input: InputStream): Message {
        val din = DataInputStream(input)
        val magic = ByteArray(4)
        din.readFully(magic)
        if (magic[0] != MAGIC_0 || magic[1] != MAGIC_1 || magic[2] != MAGIC_2 || magic[3] != MAGIC_3) {
            throw IOException("Invalid protocol magic")
        }
        val type = din.readUnsignedByte()
        val length = din.readInt()
        if (length < 0 || length > 32 * 1024 * 1024) {
            throw IOException("Invalid payload length: $length")
        }
        val payload = ByteArray(length)
        if (length > 0) din.readFully(payload)
        return Message(type, payload)
    }

    fun encodeVideoFrame(
        ptsUs: Long,
        width: Int,
        height: Int,
        codec: Int,
        data: ByteArray
    ): ByteArray {
        val buffer = ByteBuffer.allocate(8 + 2 + 2 + 1 + data.size).order(ByteOrder.BIG_ENDIAN)
        buffer.putLong(ptsUs)
        buffer.putShort(width.toShort())
        buffer.putShort(height.toShort())
        buffer.put(codec.toByte())
        buffer.put(data)
        return buffer.array()
    }

    fun helloAckJson(deviceName: String, cameraLabels: List<Pair<String, String>>): JSONObject {
        val cameras = org.json.JSONArray()
        cameraLabels.forEach { (id, label) ->
            cameras.put(JSONObject().put("id", id).put("label", label))
        }
        return JSONObject()
            .put("version", VERSION)
            .put("device", deviceName)
            .put("cameras", cameras)
    }

    fun streamStatusOk(width: Int, height: Int, fps: Int, codec: String): JSONObject =
        JSONObject()
            .put("ok", true)
            .put("width", width)
            .put("height", height)
            .put("fps", fps)
            .put("codec", codec)

    fun streamStatusError(error: String): JSONObject =
        JSONObject().put("ok", false).put("error", error)

    fun readUtf8(payload: ByteArray): String = String(payload, Charsets.UTF_8)

    fun errorPayload(message: String): ByteArray = message.toByteArray(Charsets.UTF_8)

    fun logPayload(message: String): ByteArray = message.toByteArray(Charsets.UTF_8)

    fun bytesOf(json: JSONObject): ByteArray = json.toString().toByteArray(Charsets.UTF_8)

    fun payloadToStream(json: JSONObject): StartStreamRequest = StartStreamRequest(
        width = json.optInt("width", 1280),
        height = json.optInt("height", 720),
        fps = json.optInt("fps", 30),
        camera = json.optString("camera", "BACK"),
        codec = json.optString("codec", "MJPEG"),
        jpegQuality = json.optInt("jpeg_quality", 80),
        bitrateKbps = json.optInt("bitrate_kbps", 8000),
        flash = json.optBoolean("flash", false),
        mirror = json.optBoolean("mirror", false)
    )

    fun settingsToJson(
        width: Int,
        height: Int,
        fps: Int,
        camera: String,
        jpegQuality: Int,
        mirror: Boolean,
        flash: Boolean,
        port: Int,
        autoAdapt: Boolean = true,
        codec: String = "H264",
        bitrateKbps: Int = 6000
    ): JSONObject = JSONObject()
        .put("width", width)
        .put("height", height)
        .put("fps", fps)
        .put("camera", camera)
        .put("jpeg_quality", jpegQuality)
        .put("mirror", mirror)
        .put("flash", flash)
        .put("port", port)
        .put("auto_adapt", autoAdapt)
        .put("codec", codec)
        .put("bitrate_kbps", bitrateKbps)
}

data class StartStreamRequest(
    val width: Int,
    val height: Int,
    val fps: Int,
    val camera: String,
    val codec: String,
    val jpegQuality: Int,
    val bitrateKbps: Int,
    val flash: Boolean,
    val mirror: Boolean
)
