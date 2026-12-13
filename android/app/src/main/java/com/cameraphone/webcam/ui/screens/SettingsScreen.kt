package com.cameraphone.webcam.ui.screens

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AspectRatio
import androidx.compose.material.icons.outlined.Cameraswitch
import androidx.compose.material.icons.outlined.HighQuality
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material.icons.outlined.Movie
import androidx.compose.material.icons.outlined.NetworkCheck
import androidx.compose.material.icons.outlined.PowerSettingsNew
import androidx.compose.material.icons.outlined.ScreenLockPortrait
import androidx.compose.material.icons.outlined.Speed
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.cameraphone.webcam.WebcamApp
import com.cameraphone.webcam.data.CameraFacing
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val settingsRepo = remember { (context.applicationContext as WebcamApp).settingsRepository }
    val settings by settingsRepo.settingsFlow.collectAsState(initial = null)
    val s = settings ?: return

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp)
    ) {
        Text(
            "推流设置",
            style = MaterialTheme.typography.headlineMedium,
            fontWeight = FontWeight.SemiBold
        )
        Text(
            "参数修改后实时生效，推流中自动同步到电脑端",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )

        SettingsCard(icon = Icons.Outlined.NetworkCheck, title = "网络") {
            var portText by remember(s.port) { mutableStateOf(s.port.toString()) }
            OutlinedTextField(
                value = portText,
                onValueChange = { text ->
                    portText = text.filter { it.isDigit() }.take(5)
                    portText.toIntOrNull()?.let { p ->
                        if (p in 1024..65535) {
                            scope.launch { settingsRepo.update { it.copy(port = p) } }
                        }
                    }
                },
                label = { Text("监听端口") },
                supportingText = { Text("默认 8888，USB 与无线共用") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(14.dp)
            )
        }

        SettingsCard(icon = Icons.Outlined.AspectRatio, title = "分辨率") {
            val resolutions = listOf(
                640 to 480,
                848 to 480,
                1280 to 720,
                1600 to 1200,
                1920 to 1080
            )
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                resolutions.chunked(2).forEach { rowItems ->
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        rowItems.forEach { (w, h) ->
                            FilterChip(
                                selected = s.width == w && s.height == h,
                                onClick = {
                                    scope.launch {
                                        settingsRepo.update { it.copy(width = w, height = h) }
                                    }
                                },
                                label = { Text("${w}x$h") },
                                modifier = Modifier.weight(1f)
                            )
                        }
                        if (rowItems.size == 1) {
                            Spacer(Modifier.weight(1f))
                        }
                    }
                }
            }
        }

        SettingsCard(icon = Icons.Outlined.Speed, title = "帧率 FPS") {
            val fps by animateFloatAsState(
                targetValue = s.fps.toFloat(),
                label = "fpsAnim"
            )
            Text(
                "当前：${s.fps} FPS",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Medium
            )
            Slider(
                value = fps,
                onValueChange = { v ->
                    scope.launch {
                        settingsRepo.update { it.copy(fps = v.toInt().coerceIn(5, 60)) }
                    }
                },
                valueRange = 5f..60f,
                steps = 10,
                modifier = Modifier.fillMaxWidth()
            )
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                listOf(15, 24, 30, 60).forEach { preset ->
                    FilterChip(
                        selected = s.fps == preset,
                        onClick = {
                            scope.launch {
                                settingsRepo.update { it.copy(fps = preset) }
                            }
                        },
                        label = { Text("$preset") }
                    )
                }
            }
        }

        SettingsCard(icon = Icons.Outlined.HighQuality, title = "画质与码率") {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(
                    selected = s.codec.equals("H264", true),
                    onClick = {
                        scope.launch { settingsRepo.update { it.copy(codec = "H264") } }
                    },
                    label = { Text("H.264 硬编") },
                    modifier = Modifier.weight(1f)
                )
                FilterChip(
                    selected = s.codec.equals("MJPEG", true),
                    onClick = {
                        scope.launch { settingsRepo.update { it.copy(codec = "MJPEG") } }
                    },
                    label = { Text("MJPEG") },
                    modifier = Modifier.weight(1f)
                )
            }
            Spacer(Modifier.height(8.dp))
            if (s.codec.equals("H264", true)) {
                Text(
                    "H.264 码率：${s.bitrateKbps} kbps",
                    style = MaterialTheme.typography.bodyMedium
                )
                Slider(
                    value = s.bitrateKbps.toFloat(),
                    onValueChange = { v ->
                        scope.launch {
                            settingsRepo.update { it.copy(bitrateKbps = v.toInt().coerceIn(1500, 30000)) }
                        }
                    },
                    valueRange = 1500f..30000f,
                    steps = 28,
                    modifier = Modifier.fillMaxWidth()
                )
                Text(
                    "1080p60 有线推荐 16–24 Mbps，无线推荐 8–12 Mbps。码率越高画面越细腻。",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            } else {
                val q by animateFloatAsState(
                    targetValue = s.jpegQuality.toFloat(),
                    label = "qAnim"
                )
                val estBitrate = estimateBitrate(s.width, s.height, s.fps, s.jpegQuality)
                Text(
                    "JPEG 质量：${s.jpegQuality}   估算码率：约 $estBitrate kbps",
                    style = MaterialTheme.typography.bodyMedium
                )
                Slider(
                    value = q,
                    onValueChange = { v ->
                        scope.launch {
                            settingsRepo.update { it.copy(jpegQuality = v.toInt().coerceIn(30, 95)) }
                        }
                    },
                    valueRange = 30f..95f,
                    modifier = Modifier.fillMaxWidth()
                )
                Text(
                    "质量越高画面越清晰，占用带宽与手机发热也会增加。会议建议 60-80，直播建议 80-90。",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        }

        SettingsCard(icon = Icons.Outlined.Cameraswitch, title = "摄像头与画面") {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(
                    selected = s.camera == CameraFacing.BACK,
                    onClick = {
                        scope.launch {
                            settingsRepo.update { it.copy(camera = CameraFacing.BACK) }
                        }
                    },
                    label = { Text("后置") },
                    modifier = Modifier.weight(1f)
                )
                FilterChip(
                    selected = s.camera == CameraFacing.FRONT,
                    onClick = {
                        scope.launch {
                            settingsRepo.update { it.copy(camera = CameraFacing.FRONT) }
                        }
                    },
                    label = { Text("前置") },
                    modifier = Modifier.weight(1f)
                )
            }
            Spacer(Modifier.height(8.dp))
            SwitchRow(
                icon = Icons.Outlined.Movie,
                title = "镜像画面",
                subtitle = "适合自拍 / 前置摄像头",
                checked = s.mirror,
                onCheckedChange = { checked ->
                    scope.launch { settingsRepo.update { it.copy(mirror = checked) } }
                }
            )
            SwitchRow(
                icon = Icons.Outlined.PowerSettingsNew,
                title = "补光灯",
                subtitle = "部分设备不支持时会忽略",
                checked = s.flash,
                onCheckedChange = { checked ->
                    scope.launch { settingsRepo.update { it.copy(flash = checked) } }
                }
            )
        }

        SettingsCard(icon = Icons.Outlined.ScreenLockPortrait, title = "运行行为") {
            SwitchRow(
                icon = Icons.Outlined.ScreenLockPortrait,
                title = "推流时保持唤醒",
                subtitle = "应用在前台时屏幕常亮；推流中息屏后仍保 CPU/相机",
                checked = s.keepScreenOn,
                onCheckedChange = { checked ->
                    scope.launch { settingsRepo.update { it.copy(keepScreenOn = checked) } }
                }
            )
            SwitchRow(
                icon = Icons.Outlined.Movie,
                title = "本地预览画面",
                subtitle = "关闭可省电；推流到电脑不受影响",
                checked = s.previewEnabled,
                onCheckedChange = { checked ->
                    scope.launch { settingsRepo.update { it.copy(previewEnabled = checked) } }
                }
            )
            SwitchRow(
                icon = Icons.Outlined.Speed,
                title = "自动降档",
                subtitle = "帧率不足时自动降画质/分辨率；关闭后始终按设定值编码",
                checked = s.autoAdapt,
                onCheckedChange = { checked ->
                    scope.launch { settingsRepo.update { it.copy(autoAdapt = checked) } }
                }
            )
            SwitchRow(
                icon = Icons.Outlined.PowerSettingsNew,
                title = "启动应用时自动开服务",
                subtitle = "打开 App 即监听端口",
                checked = s.autoStartOnLaunch,
                onCheckedChange = { checked ->
                    scope.launch { settingsRepo.update { it.copy(autoStartOnLaunch = checked) } }
                }
            )
        }

        Card(
            shape = RoundedCornerShape(16.dp),
            colors = CardDefaults.cardColors(
                containerColor = MaterialTheme.colorScheme.surfaceContainer
            )
        ) {
            Row(Modifier.padding(16.dp), verticalAlignment = Alignment.Top) {
                Icon(Icons.Outlined.Info, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                Spacer(Modifier.width(12.dp))
                Text(
                    "在 OBS Studio / B站直播姬 / 抖音直播伴侣 / 腾讯会议 / 钉钉 / 微信 / QQ 中选择「CameraPhone Virtual Camera」。若设备列表为空，请在电脑端点击「管理员修复注册」后重启目标软件。",
                    style = MaterialTheme.typography.bodySmall
                )
            }
        }

        Spacer(Modifier.height(24.dp))
    }
}

@Composable
private fun SettingsCard(
    icon: ImageVector,
    title: String,
    content: @Composable () -> Unit
) {
    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(18.dp),
        colors = CardDefaults.cardColors(
            containerColor = MaterialTheme.colorScheme.surfaceContainer
        )
    ) {
        Column(
            modifier = Modifier.padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(icon, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                Spacer(Modifier.width(10.dp))
                Text(
                    title,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold
                )
            }
            content()
        }
    }
}

@Composable
private fun SwitchRow(
    icon: ImageVector,
    title: String,
    subtitle: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Icon(icon, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant)
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge)
            Text(
                subtitle,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
        Switch(checked = checked, onCheckedChange = onCheckedChange)
    }
}

private fun estimateBitrate(w: Int, h: Int, fps: Int, quality: Int): Int {
    // Rough MJPEG estimate: pixels * fps * bits_per_pixel
    val qFactor = quality / 100.0
    val bpp = 0.04 + qFactor * 0.20
    val kbps = (w.toLong() * h * fps * bpp) / 1000.0
    return kbps.toInt().coerceIn(200, 40000)
}
