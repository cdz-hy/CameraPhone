package com.cameraphone.webcam

import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Surface
import androidx.compose.ui.Modifier
import androidx.lifecycle.lifecycleScope
import com.cameraphone.webcam.service.MainActivityLifecycleOwner
import com.cameraphone.webcam.service.StreamService
import com.cameraphone.webcam.ui.WebcamRoot
import com.cameraphone.webcam.ui.theme.CameraPhoneTheme
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        val weakSelf = java.lang.ref.WeakReference(this)
        MainActivityLifecycleOwner.current = this
        StreamService.lifecycleOwnerProvider = { weakSelf.get() }

        setContent {
            CameraPhoneTheme {
                Surface(modifier = Modifier.fillMaxSize()) {
                    WebcamRoot()
                }
            }
        }

        // The only reliable "keep screen on" on modern Android is the window flag.
        // SCREEN_BRIGHT_WAKE_LOCK is deprecated and no longer keeps the display up.
        lifecycleScope.launch {
            (application as WebcamApp).settingsRepository.settingsFlow.collectLatest { settings ->
                applyKeepScreenOn(settings.keepScreenOn)
            }
        }

        lifecycleScope.launch {
            val settings = (application as WebcamApp).settingsRepository.current()
            if (settings.autoStartOnLaunch) {
                StreamService.start(this@MainActivity)
            }
        }
    }

    private fun applyKeepScreenOn(enabled: Boolean) {
        if (enabled) {
            window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        } else {
            window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
    }

    override fun onStart() {
        super.onStart()
        MainActivityLifecycleOwner.current = this
        StreamService.lifecycleOwnerProvider = { this }
    }

    override fun onDestroy() {
        if (MainActivityLifecycleOwner.current === this) {
            MainActivityLifecycleOwner.current = null
            StreamService.lifecycleOwnerProvider = null
        } else if (!isChangingConfigurations) {
            StreamService.lifecycleOwnerProvider = null
        }
        super.onDestroy()
    }
}
