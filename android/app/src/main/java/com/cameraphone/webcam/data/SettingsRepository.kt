package com.cameraphone.webcam.data

import android.content.Context
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

private val Context.dataStore by preferencesDataStore(name = "camera_phone_settings")

enum class CameraFacing { BACK, FRONT }

data class StreamSettings(
    val port: Int = 8888,
    val width: Int = 1920,
    val height: Int = 1080,
    val fps: Int = 60,
    val jpegQuality: Int = 75,
    val camera: CameraFacing = CameraFacing.BACK,
    val mirror: Boolean = false,
    val flash: Boolean = false,
    val keepScreenOn: Boolean = true,
    val autoStartOnLaunch: Boolean = false,
    val previewEnabled: Boolean = true,
    val autoAdapt: Boolean = true,
    /** "H264" = hardware encoder, "MJPEG" = legacy software path. */
    val codec: String = "H264",
    val bitrateKbps: Int = 16000
)

class SettingsRepository(private val context: Context) {
    private object Keys {
        val PORT = intPreferencesKey("port")
        val WIDTH = intPreferencesKey("width")
        val HEIGHT = intPreferencesKey("height")
        val FPS = intPreferencesKey("fps")
        val QUALITY = intPreferencesKey("quality")
        val CAMERA = stringPreferencesKey("camera")
        val MIRROR = booleanPreferencesKey("mirror")
        val FLASH = booleanPreferencesKey("flash")
        val KEEP_SCREEN = booleanPreferencesKey("keep_screen")
        val AUTO_START = booleanPreferencesKey("auto_start")
        val PREVIEW_ENABLED = booleanPreferencesKey("preview_enabled")
        val AUTO_ADAPT = booleanPreferencesKey("auto_adapt")
        val CODEC = stringPreferencesKey("codec")
        val BITRATE = intPreferencesKey("bitrate_kbps")
    }

    val settingsFlow: Flow<StreamSettings> = context.dataStore.data.map { prefs ->
        StreamSettings(
            port = prefs[Keys.PORT] ?: 8888,
            width = prefs[Keys.WIDTH] ?: 1920,
            height = prefs[Keys.HEIGHT] ?: 1080,
            fps = prefs[Keys.FPS] ?: 60,
            jpegQuality = prefs[Keys.QUALITY] ?: 75,
            camera = runCatching {
                CameraFacing.valueOf(prefs[Keys.CAMERA] ?: CameraFacing.BACK.name)
            }.getOrDefault(CameraFacing.BACK),
            mirror = prefs[Keys.MIRROR] ?: false,
            flash = prefs[Keys.FLASH] ?: false,
            keepScreenOn = prefs[Keys.KEEP_SCREEN] ?: true,
            autoStartOnLaunch = prefs[Keys.AUTO_START] ?: false,
            previewEnabled = prefs[Keys.PREVIEW_ENABLED] ?: true,
            autoAdapt = prefs[Keys.AUTO_ADAPT] ?: true,
            codec = prefs[Keys.CODEC] ?: "H264",
            bitrateKbps = prefs[Keys.BITRATE] ?: 16000
        )
    }

    suspend fun current(): StreamSettings = settingsFlow.first()

    suspend fun update(transform: (StreamSettings) -> StreamSettings) {
        val next = transform(current())
        context.dataStore.edit { prefs ->
            prefs[Keys.PORT] = next.port
            prefs[Keys.WIDTH] = next.width
            prefs[Keys.HEIGHT] = next.height
            prefs[Keys.FPS] = next.fps
            prefs[Keys.QUALITY] = next.jpegQuality
            prefs[Keys.CAMERA] = next.camera.name
            prefs[Keys.MIRROR] = next.mirror
            prefs[Keys.FLASH] = next.flash
            prefs[Keys.KEEP_SCREEN] = next.keepScreenOn
            prefs[Keys.AUTO_START] = next.autoStartOnLaunch
            prefs[Keys.PREVIEW_ENABLED] = next.previewEnabled
            prefs[Keys.AUTO_ADAPT] = next.autoAdapt
            prefs[Keys.CODEC] = next.codec
            prefs[Keys.BITRATE] = next.bitrateKbps
        }
    }
}
