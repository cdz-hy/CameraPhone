package com.cameraphone.webcam.ui.screens

import android.Manifest
import android.content.pm.PackageManager
import androidx.camera.view.PreviewView
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Cable
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material.icons.outlined.FlashOff
import androidx.compose.material.icons.outlined.FlashOn
import androidx.compose.material.icons.outlined.Hd
import androidx.compose.material.icons.outlined.LinkOff
import androidx.compose.material.icons.outlined.NetworkWifi
import androidx.compose.material.icons.outlined.PlayArrow
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material.icons.outlined.Stop
import androidx.compose.material.icons.outlined.Videocam
import androidx.compose.material.icons.outlined.VideocamOff
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import com.cameraphone.webcam.WebcamApp
import com.cameraphone.webcam.camera.CameraSession
import com.cameraphone.webcam.data.CameraFacing
import com.cameraphone.webcam.service.MainActivityLifecycleOwner
import com.cameraphone.webcam.service.ServiceState
import com.cameraphone.webcam.service.StreamService
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun HomeScreen() {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val scope = rememberCoroutineScope()
    val clipboard = LocalClipboardManager.current
    val settingsRepo = remember { (context.applicationContext as WebcamApp).settingsRepository }
    val settings by settingsRepo.settingsFlow.collectAsState(
        initial = null
    )
    val serviceState by StreamService.state.collectAsState()

    var previewView by remember { mutableStateOf<PreviewView?>(null) }
    var cameraReady by remember { mutableStateOf(false) }

    DisposableEffect(Unit) {
        MainActivityLifecycleOwner.current = lifecycleOwner
        StreamService.lifecycleOwnerProvider = { lifecycleOwner }
        onDispose {
            if (MainActivityLifecycleOwner.current === lifecycleOwner) {
                MainActivityLifecycleOwner.current = null
            }
        }
    }

    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                MainActivityLifecycleOwner.current = lifecycleOwner
                StreamService.lifecycleOwnerProvider = { lifecycleOwner }
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
        }
    }

    val hasCameraPermission = ContextCompat.checkSelfPermission(
        context, Manifest.permission.CAMERA
    ) == PackageManager.PERMISSION_GRANTED
    val previewEnabled = settings?.previewEnabled ?: true

    LaunchedEffect(hasCameraPermission, serviceState.streaming, settings, previewView, previewEnabled) {
        if (!hasCameraPermission) return@LaunchedEffect
        CameraSession.ensure(context)
        CameraSession.setPreviewEnabled(previewEnabled)
        if (previewEnabled && previewView != null) {
            CameraSession.attachPreview(previewView!!)
            cameraReady = true
            if (!serviceState.streaming) {
                settings?.let { CameraSession.startPreview(lifecycleOwner, it) }
            }
        } else if (!previewEnabled && !serviceState.streaming) {
            // Fully stop camera when idle and preview is off to save power.
            CameraSession.stop()
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp)
    ) {
        Text(
            text = "CameraPhone",
            style = MaterialTheme.typography.headlineMedium,
            fontWeight = FontWeight.SemiBold
        )
        Text(
            text = "把手机摄像头变成电脑摄像头",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )

        // Preview
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(20.dp),
            colors = CardDefaults.cardColors(
                containerColor = MaterialTheme.colorScheme.surfaceContainerHighest
            )
        ) {
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .aspectRatio(3f / 4f)
            ) {
                if (hasCameraPermission && previewEnabled) {
                    AndroidView(
                        factory = { ctx ->
                            PreviewView(ctx).also { pv ->
                                pv.scaleType = PreviewView.ScaleType.FILL_CENTER
                                previewView = pv
                            }
                        },
                        modifier = Modifier.fillMaxSize()
                    )
                } else if (hasCameraPermission) {
                    Column(
                        modifier = Modifier
                            .fillMaxSize()
                            .padding(24.dp),
                        verticalArrangement = Arrangement.Center,
                        horizontalAlignment = Alignment.CenterHorizontally
                    ) {
                        Icon(
                            Icons.Outlined.VideocamOff,
                            contentDescription = null,
                            modifier = Modifier.size(48.dp),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Spacer(Modifier.height(12.dp))
                        Text(
                            "本地预览已关闭（省电）",
                            textAlign = TextAlign.Center,
                            style = MaterialTheme.typography.bodyMedium
                        )
                        Spacer(Modifier.height(4.dp))
                        Text(
                            if (serviceState.streaming) "电脑端仍在接收画面" else "开启预览可实时取景",
                            textAlign = TextAlign.Center,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Spacer(Modifier.height(16.dp))
                        FilledTonalButton(onClick = {
                            scope.launch {
                                settingsRepo.update { it.copy(previewEnabled = true) }
                            }
                        }) {
                            Text("开启预览")
                        }
                    }
                } else {
                    Column(
                        modifier = Modifier
                            .fillMaxSize()
                            .padding(24.dp),
                        verticalArrangement = Arrangement.Center,
                        horizontalAlignment = Alignment.CenterHorizontally
                    ) {
                        Icon(
                            Icons.Outlined.VideocamOff,
                            contentDescription = null,
                            modifier = Modifier.size(48.dp),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Spacer(Modifier.height(12.dp))
                        Text(
                            "需要相机权限才能预览与推流",
                            textAlign = TextAlign.Center,
                            style = MaterialTheme.typography.bodyMedium
                        )
                    }
                }

                // Status overlay
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = MaterialTheme.colorScheme.scrim.copy(alpha = 0.55f),
                    modifier = Modifier
                        .align(Alignment.TopStart)
                        .padding(12.dp)
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp)
                    ) {
                        Box(
                            modifier = Modifier
                                .size(8.dp)
                                .clip(CircleShape)
                                .background(
                                    if (serviceState.streaming) MaterialTheme.colorScheme.primary
                                    else MaterialTheme.colorScheme.outline
                                )
                        )
                        Spacer(Modifier.width(8.dp))
                        Text(
                            text = if (serviceState.streaming) {
                                "推流中  ${serviceState.measuredFps} FPS"
                            } else {
                                "预览  ${settings?.width ?: "-"}x${settings?.height ?: "-"}"
                            },
                            color = androidx.compose.ui.graphics.Color.White,
                            style = MaterialTheme.typography.labelMedium
                        )
                    }
                }

                // Camera switch + flash + preview toggle
                Row(
                    modifier = Modifier
                        .align(Alignment.BottomEnd)
                        .padding(12.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    val iconScale by animateFloatAsState(
                        targetValue = if (serviceState.streaming) 0.92f else 1f,
                        animationSpec = spring(),
                        label = "iconScale"
                    )
                    FilledTonalIconButton(
                        onClick = {
                            scope.launch {
                                settingsRepo.update {
                                    it.copy(previewEnabled = !(it.previewEnabled))
                                }
                            }
                        },
                        modifier = Modifier.scale(iconScale)
                    ) {
                        Icon(
                            if (previewEnabled) Icons.Outlined.Videocam else Icons.Outlined.VideocamOff,
                            contentDescription = if (previewEnabled) "关闭预览" else "开启预览"
                        )
                    }
                    FilledTonalIconButton(
                        onClick = {
                            scope.launch {
                                val next = if (settings?.camera == CameraFacing.FRONT) {
                                    CameraFacing.BACK
                                } else {
                                    CameraFacing.FRONT
                                }
                                settingsRepo.update { it.copy(camera = next) }
                                if (!serviceState.streaming) {
                                    CameraSession.stop()
                                    CameraSession.startPreview(
                                        lifecycleOwner,
                                        settingsRepo.current().copy(camera = next)
                                    )
                                }
                            }
                        },
                        modifier = Modifier.scale(iconScale)
                    ) {
                        Icon(Icons.Outlined.Refresh, contentDescription = "切换摄像头")
                    }
                }
            }
        }

        // Connection info
        ConnectionInfoCard(
            serviceState = serviceState,
            onCopy = { text -> clipboard.setText(AnnotatedString(text)) }
        )

        // Controls
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            val isRunning = serviceState.serverRunning
            Button(
                onClick = {
                    if (isRunning) {
                        StreamService.stop(context)
                    } else {
                        StreamService.start(context)
                    }
                },
                modifier = Modifier
                    .weight(1f)
                    .height(52.dp),
                shape = RoundedCornerShape(16.dp)
            ) {
                Icon(
                    if (isRunning) Icons.Outlined.Stop else Icons.Outlined.PlayArrow,
                    contentDescription = null
                )
                Spacer(Modifier.width(8.dp))
                Text(if (isRunning) "停止服务" else "启动服务")
            }

            FilledTonalButton(
                onClick = {
                    scope.launch {
                        val s = settingsRepo.current()
                        StreamService.start(context)
                        // restart with latest port
                        android.os.Handler(android.os.Looper.getMainLooper()).postDelayed({
                            StreamService.stop(context)
                            android.os.Handler(android.os.Looper.getMainLooper()).postDelayed({
                                StreamService.start(context)
                            }, 300)
                        }, 200)
                    }
                },
                modifier = Modifier.height(52.dp),
                shape = RoundedCornerShape(16.dp)
            ) {
                Icon(Icons.Outlined.Refresh, contentDescription = null)
                Spacer(Modifier.width(8.dp))
                Text("重启")
            }
        }

        // Quick presets
        Text(
            "快捷画质",
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.Medium
        )
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            val presets = listOf(
                Triple("流畅 480p", 640 to 480, 30),
                Triple("平衡 720p", 1280 to 720, 30),
                Triple("清晰 1080p", 1920 to 1080, 30),
                Triple("高帧 720p60", 1280 to 720, 60)
            )
            presets.forEach { (label, wh, fps) ->
                val selected = settings?.width == wh.first &&
                    settings?.height == wh.second &&
                    settings?.fps == fps
                FilterChip(
                    selected = selected,
                    onClick = {
                        scope.launch {
                            settingsRepo.update {
                                it.copy(width = wh.first, height = wh.second, fps = fps)
                            }
                            if (!serviceState.streaming) {
                                CameraSession.stop()
                                CameraSession.startPreview(
                                    lifecycleOwner,
                                    settingsRepo.current()
                                )
                            }
                        }
                    },
                    label = { Text(label) },
                    leadingIcon = if (selected) {
                        {
                            Icon(
                                Icons.Outlined.CheckCircle,
                                contentDescription = null,
                                modifier = Modifier.size(18.dp)
                            )
                        }
                    } else null,
                    colors = androidx.compose.material3.FilterChipDefaults.filterChipColors(
                        selectedContainerColor = MaterialTheme.colorScheme.primaryContainer
                    )
                )
            }
        }

        // Status message
        AnimatedVisibility(
            visible = serviceState.statusMessage.isNotBlank(),
            enter = expandVertically(tween(220)) + fadeIn(),
            exit = shrinkVertically(tween(180)) + fadeOut()
        ) {
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(16.dp),
                colors = CardDefaults.cardColors(
                    containerColor = MaterialTheme.colorScheme.surfaceContainer
                )
            ) {
                Row(
                    modifier = Modifier.padding(16.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Icon(
                        Icons.Outlined.Hd,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.primary
                    )
                    Spacer(Modifier.width(12.dp))
                    Text(
                        serviceState.statusMessage,
                        style = MaterialTheme.typography.bodyMedium
                    )
                }
            }
        }

        Spacer(Modifier.height(24.dp))
    }
}

@Composable
private fun ConnectionInfoCard(
    serviceState: ServiceState,
    onCopy: (String) -> Unit
) {
    val elevation by animateDpAsState(
        targetValue = if (serviceState.serverRunning) 1.dp else 0.dp,
        label = "cardElev"
    )

    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        colors = CardDefaults.cardColors(
            containerColor = MaterialTheme.colorScheme.secondaryContainer
        ),
        elevation = CardDefaults.cardElevation(defaultElevation = elevation)
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text(
                "连接信息",
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.SemiBold
            )

            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(
                    Icons.Outlined.NetworkWifi,
                    contentDescription = null,
                    modifier = Modifier.size(18.dp),
                    tint = MaterialTheme.colorScheme.onSecondaryContainer
                )
                Spacer(Modifier.width(8.dp))
                Text(
                    text = if (serviceState.localIps.isEmpty()) {
                        "无线：未检测到局域网 IP"
                    } else {
                        "无线：${serviceState.localIps.joinToString(" / ")}:${serviceState.port}"
                    },
                    style = MaterialTheme.typography.bodyMedium,
                    fontFamily = FontFamily.Monospace,
                    modifier = Modifier.weight(1f)
                )
                IconButton(onClick = {
                    val ip = serviceState.localIps.firstOrNull() ?: return@IconButton
                    onCopy("$ip:${serviceState.port}")
                }) {
                    Icon(Icons.Outlined.ContentCopy, contentDescription = "复制无线地址")
                }
            }

            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(
                    Icons.Outlined.Cable,
                    contentDescription = null,
                    modifier = Modifier.size(18.dp),
                    tint = MaterialTheme.colorScheme.onSecondaryContainer
                )
                Spacer(Modifier.width(8.dp))
                Text(
                    text = "USB：adb forward tcp:${serviceState.port} tcp:${serviceState.port}",
                    style = MaterialTheme.typography.bodySmall,
                    fontFamily = FontFamily.Monospace,
                    modifier = Modifier.weight(1f)
                )
                IconButton(onClick = {
                    onCopy("adb forward tcp:${serviceState.port} tcp:${serviceState.port}")
                }) {
                    Icon(Icons.Outlined.ContentCopy, contentDescription = "复制 USB 命令")
                }
            }

            AnimatedVisibility(
                visible = serviceState.clientAddress != null,
                enter = expandVertically() + fadeIn(),
                exit = shrinkVertically() + fadeOut()
            ) {
                AssistChip(
                    onClick = {},
                    label = { Text("电脑已连接  ${serviceState.clientAddress}") },
                    leadingIcon = {
                        Icon(Icons.Outlined.CheckCircle, contentDescription = null)
                    }
                )
            }

            if (serviceState.clientAddress == null && serviceState.serverRunning) {
                AssistChip(
                    onClick = {},
                    label = { Text("等待电脑连接") },
                    leadingIcon = {
                        Icon(Icons.Outlined.LinkOff, contentDescription = null)
                    }
                )
            }
        }
    }
}
