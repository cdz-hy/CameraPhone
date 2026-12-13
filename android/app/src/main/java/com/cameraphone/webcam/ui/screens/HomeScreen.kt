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
import androidx.compose.foundation.BorderStroke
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
import androidx.compose.material.icons.outlined.Cameraswitch
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material.icons.outlined.FlashOff
import androidx.compose.material.icons.outlined.FlashOn
import androidx.compose.material.icons.outlined.Hd
import androidx.compose.material.icons.outlined.LinkOff
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material.icons.outlined.NetworkWifi
import androidx.compose.material.icons.outlined.PlayArrow
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material.icons.outlined.Stop
import androidx.compose.material.icons.outlined.Videocam
import androidx.compose.material.icons.outlined.VideocamOff
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.MaterialTheme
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.cameraphone.webcam.BuildConfig
import com.cameraphone.webcam.WebcamApp
import com.cameraphone.webcam.camera.CameraSession
import com.cameraphone.webcam.data.CameraFacing
import com.cameraphone.webcam.service.MainActivityLifecycleOwner
import com.cameraphone.webcam.service.ServiceState
import com.cameraphone.webcam.service.StreamService
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private data class QualityPreset(
    val label: String,
    val width: Int,
    val height: Int,
    val fps: Int,
    val bitrateKbps: Int
)

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun HomeScreen() {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val scope = rememberCoroutineScope()
    val clipboard = LocalClipboardManager.current
    val settingsRepo = remember { (context.applicationContext as WebcamApp).settingsRepository }
    val settings by settingsRepo.settingsFlow.collectAsState(initial = null)
    val serviceState by StreamService.state.collectAsState()

    var previewView by remember { mutableStateOf<PreviewView?>(null) }
    var copiedTag by remember { mutableStateOf<String?>(null) }

    DisposableEffect(previewView) {
        val currentPreview = previewView
        onDispose {
            if (currentPreview != null) {
                CameraSession.detachPreview(currentPreview)
            }
        }
    }

    LaunchedEffect(copiedTag) {
        if (copiedTag != null) {
            delay(1800)
            copiedTag = null
        }
    }

    DisposableEffect(lifecycleOwner) {
        val ownerRef = java.lang.ref.WeakReference(lifecycleOwner)
        MainActivityLifecycleOwner.current = lifecycleOwner
        StreamService.lifecycleOwnerProvider = { ownerRef.get() }
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                MainActivityLifecycleOwner.current = lifecycleOwner
                StreamService.lifecycleOwnerProvider = { ownerRef.get() }
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
            if (MainActivityLifecycleOwner.current === lifecycleOwner) {
                MainActivityLifecycleOwner.current = null
                StreamService.lifecycleOwnerProvider = null
            }
            CameraSession.detachPreview(previewView)
        }
    }

    val hasCameraPermission = ContextCompat.checkSelfPermission(
        context, Manifest.permission.CAMERA
    ) == PackageManager.PERMISSION_GRANTED
    val previewEnabled = settings?.previewEnabled ?: true
    val flashOn = settings?.flash ?: false

    LaunchedEffect(hasCameraPermission, serviceState.streaming, settings, previewView, previewEnabled) {
        if (!hasCameraPermission) return@LaunchedEffect
        CameraSession.ensure(context)
        CameraSession.setPreviewEnabled(previewEnabled)
        if (previewEnabled && previewView != null) {
            CameraSession.attachPreview(previewView!!)
            if (!serviceState.streaming) {
                settings?.let { CameraSession.startPreview(lifecycleOwner, it) }
            }
        } else if (!previewEnabled && !serviceState.streaming) {
            CameraSession.stop()
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp)
    ) {
        // Compact studio header row
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween
        ) {
            Column {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = "CameraPhone",
                        style = MaterialTheme.typography.titleLarge,
                        fontWeight = FontWeight.Bold
                    )
                    Spacer(Modifier.width(8.dp))
                    Surface(
                        shape = RoundedCornerShape(6.dp),
                        color = MaterialTheme.colorScheme.primaryContainer
                    ) {
                        Text(
                            text = "v${BuildConfig.VERSION_NAME}",
                            style = MaterialTheme.typography.labelSmall,
                            fontWeight = FontWeight.Bold,
                            color = MaterialTheme.colorScheme.onPrimaryContainer,
                            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp)
                        )
                    }
                }
                Text(
                    text = "1080P 60FPS 超低延迟虚拟摄像头",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }

            // Live service pill
            val pillBg = when {
                serviceState.streaming -> Color(0xFFEF4444)
                serviceState.serverRunning -> MaterialTheme.colorScheme.primaryContainer
                else -> MaterialTheme.colorScheme.surfaceVariant
            }
            val pillFg = when {
                serviceState.streaming -> Color.White
                serviceState.serverRunning -> MaterialTheme.colorScheme.onPrimaryContainer
                else -> MaterialTheme.colorScheme.onSurfaceVariant
            }
            Surface(
                shape = RoundedCornerShape(20.dp),
                color = pillBg
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp)
                ) {
                    Box(
                        modifier = Modifier
                            .size(7.dp)
                            .clip(CircleShape)
                            .background(pillFg)
                    )
                    Spacer(Modifier.width(6.dp))
                    Text(
                        text = when {
                            serviceState.streaming -> "LIVE ${serviceState.measuredFps} FPS"
                            serviceState.serverRunning -> "待连接"
                            else -> "未启动"
                        },
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.Bold,
                        color = pillFg
                    )
                }
            }
        }

        // Cinema Viewfinder Card (compact 16:10 so Start CTA & Connection card stay above the fold!)
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(20.dp),
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
            colors = CardDefaults.cardColors(containerColor = Color(0xFF070B0A))
        ) {
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .aspectRatio(16f / 10f)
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
                            .padding(20.dp),
                        verticalArrangement = Arrangement.Center,
                        horizontalAlignment = Alignment.CenterHorizontally
                    ) {
                        Icon(
                            Icons.Outlined.VideocamOff,
                            contentDescription = null,
                            modifier = Modifier.size(40.dp),
                            tint = Color(0xFF8BA39D)
                        )
                        Spacer(Modifier.height(8.dp))
                        Text(
                            "本地预览已关闭（省电模式）",
                            textAlign = TextAlign.Center,
                            style = MaterialTheme.typography.bodyMedium,
                            color = Color(0xFFE5F0EC)
                        )
                        Spacer(Modifier.height(2.dp))
                        Text(
                            if (serviceState.streaming) "电脑端正在全速接收实时画面" else "点击下方按钮可重新开启取景",
                            textAlign = TextAlign.Center,
                            style = MaterialTheme.typography.bodySmall,
                            color = Color(0xFF8BA39D)
                        )
                        Spacer(Modifier.height(12.dp))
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
                            .padding(20.dp),
                        verticalArrangement = Arrangement.Center,
                        horizontalAlignment = Alignment.CenterHorizontally
                    ) {
                        Icon(
                            Icons.Outlined.VideocamOff,
                            contentDescription = null,
                            modifier = Modifier.size(40.dp),
                            tint = Color(0xFF8BA39D)
                        )
                        Spacer(Modifier.height(10.dp))
                        Text(
                            "需要相机权限才能预览与推流",
                            textAlign = TextAlign.Center,
                            style = MaterialTheme.typography.bodyMedium,
                            color = Color(0xFFE5F0EC)
                        )
                    }
                }

                // Floating top-left HUD specs badge
                Surface(
                    shape = RoundedCornerShape(10.dp),
                    color = Color.Black.copy(alpha = 0.58f),
                    modifier = Modifier
                        .align(Alignment.TopStart)
                        .padding(10.dp)
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier.padding(horizontal = 9.dp, vertical = 5.dp)
                    ) {
                        Box(
                            modifier = Modifier
                                .size(7.dp)
                                .clip(CircleShape)
                                .background(
                                    if (serviceState.streaming) Color(0xFFEF4444)
                                    else Color(0xFF10B981)
                                )
                        )
                        Spacer(Modifier.width(7.dp))
                        val resText = "${settings?.width ?: 1920}×${settings?.height ?: 1080}"
                        val fpsText = "${settings?.fps ?: 60}fps"
                        val codecText = settings?.codec ?: "H264"
                        Text(
                            text = if (serviceState.streaming) {
                                "推流中 · ${serviceState.measuredFps} FPS · $codecText"
                            } else {
                                "$resText · $fpsText · $codecText"
                            },
                            color = Color.White,
                            style = MaterialTheme.typography.labelSmall,
                            fontWeight = FontWeight.Medium
                        )
                    }
                }

                // Floating top-right camera label badge
                Surface(
                    shape = RoundedCornerShape(10.dp),
                    color = Color.Black.copy(alpha = 0.52f),
                    modifier = Modifier
                        .align(Alignment.TopEnd)
                        .padding(10.dp)
                ) {
                    Text(
                        text = if (settings?.camera == CameraFacing.FRONT) "前置镜头" else "后置主摄",
                        color = Color.White.copy(alpha = 0.92f),
                        style = MaterialTheme.typography.labelSmall,
                        modifier = Modifier.padding(horizontal = 9.dp, vertical = 5.dp)
                    )
                }

                // Floating bottom-right frosted viewfinder controls (Flash + Preview + Switch)
                Row(
                    modifier = Modifier
                        .align(Alignment.BottomEnd)
                        .padding(10.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    val iconScale by animateFloatAsState(
                        targetValue = if (serviceState.streaming) 0.94f else 1f,
                        animationSpec = spring(),
                        label = "iconScale"
                    )
                    val hudBtnColors = IconButtonDefaults.iconButtonColors(
                        containerColor = Color.Black.copy(alpha = 0.55f),
                        contentColor = Color.White
                    )
                    // Torch / flashlight quick toggle
                    IconButton(
                        onClick = {
                            scope.launch {
                                val nextFlash = !(settings?.flash ?: false)
                                settingsRepo.update { it.copy(flash = nextFlash) }
                                CameraSession.setFlash(nextFlash)
                            }
                        },
                        colors = if (flashOn) {
                            IconButtonDefaults.iconButtonColors(
                                containerColor = Color(0xFF10B981),
                                contentColor = Color(0xFF031C15)
                            )
                        } else hudBtnColors,
                        modifier = Modifier.scale(iconScale)
                    ) {
                        Icon(
                            if (flashOn) Icons.Outlined.FlashOn else Icons.Outlined.FlashOff,
                            contentDescription = if (flashOn) "关闭补光灯" else "开启补光灯",
                            modifier = Modifier.size(20.dp)
                        )
                    }
                    // Preview toggle (battery saver)
                    IconButton(
                        onClick = {
                            scope.launch {
                                settingsRepo.update { it.copy(previewEnabled = !it.previewEnabled) }
                            }
                        },
                        colors = hudBtnColors,
                        modifier = Modifier.scale(iconScale)
                    ) {
                        Icon(
                            if (previewEnabled) Icons.Outlined.Videocam else Icons.Outlined.VideocamOff,
                            contentDescription = if (previewEnabled) "关闭预览" else "开启预览",
                            modifier = Modifier.size(20.dp)
                        )
                    }
                    // Camera facing switch
                    IconButton(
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
                        colors = hudBtnColors,
                        modifier = Modifier.scale(iconScale)
                    ) {
                        Icon(
                            Icons.Outlined.Cameraswitch,
                            contentDescription = "切换摄像头",
                            modifier = Modifier.size(20.dp)
                        )
                    }
                }
            }
        }

        // Primary Service CTA directly below viewfinder (always visible above the fold)
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            val isRunning = serviceState.serverRunning
            Button(
                onClick = {
                    if (isRunning) StreamService.stop(context) else StreamService.start(context)
                },
                colors = if (isRunning) {
                    ButtonDefaults.buttonColors(
                        containerColor = MaterialTheme.colorScheme.error,
                        contentColor = MaterialTheme.colorScheme.onError
                    )
                } else {
                    ButtonDefaults.buttonColors(
                        containerColor = MaterialTheme.colorScheme.primary,
                        contentColor = MaterialTheme.colorScheme.onPrimary
                    )
                },
                modifier = Modifier
                    .weight(1f)
                    .height(52.dp),
                shape = RoundedCornerShape(14.dp)
            ) {
                Icon(
                    if (isRunning) Icons.Outlined.Stop else Icons.Outlined.PlayArrow,
                    contentDescription = null
                )
                Spacer(Modifier.width(8.dp))
                Text(
                    if (isRunning) "停止推流服务" else "启动推流服务",
                    fontWeight = FontWeight.Bold
                )
            }

            FilledTonalButton(
                onClick = {
                    scope.launch {
                        StreamService.stop(context)
                        delay(280)
                        StreamService.start(context)
                    }
                },
                modifier = Modifier.height(52.dp),
                shape = RoundedCornerShape(14.dp)
            ) {
                Icon(Icons.Outlined.Refresh, contentDescription = null)
                Spacer(Modifier.width(6.dp))
                Text("重启")
            }
        }

        // Connection Info Card with live copy confirmation
        ConnectionInfoCard(
            serviceState = serviceState,
            copiedTag = copiedTag,
            onCopy = { tag, text ->
                clipboard.setText(AnnotatedString(text))
                copiedTag = tag
            }
        )

        // Quick Quality Presets (including 1080p60 Studio USB mode!)
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
            colors = CardDefaults.cardColors(
                containerColor = MaterialTheme.colorScheme.surfaceContainer
            )
        ) {
            Column(
                modifier = Modifier.padding(14.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        "快捷画质预设",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold
                    )
                    Text(
                        "实时同步电脑端",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.primary
                    )
                }
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    val presets = listOf(
                        QualityPreset("超清 1080p60", 1920, 1080, 60, 16000),
                        QualityPreset("清晰 1080p30", 1920, 1080, 30, 12000),
                        QualityPreset("高帧 720p60", 1280, 720, 60, 12000),
                        QualityPreset("平衡 720p30", 1280, 720, 30, 8000),
                        QualityPreset("流畅 480p", 640, 480, 30, 4000)
                    )
                    presets.forEach { preset ->
                        val selected = settings?.width == preset.width &&
                            settings?.height == preset.height &&
                            settings?.fps == preset.fps
                        FilterChip(
                            selected = selected,
                            onClick = {
                                scope.launch {
                                    settingsRepo.update {
                                        it.copy(
                                            width = preset.width,
                                            height = preset.height,
                                            fps = preset.fps,
                                            codec = "H264",
                                            bitrateKbps = preset.bitrateKbps
                                        )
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
                            label = { Text(preset.label) },
                            leadingIcon = if (selected) {
                                {
                                    Icon(
                                        Icons.Outlined.CheckCircle,
                                        contentDescription = null,
                                        modifier = Modifier.size(16.dp)
                                    )
                                }
                            } else null,
                            colors = FilterChipDefaults.filterChipColors(
                                selectedContainerColor = MaterialTheme.colorScheme.primaryContainer,
                                selectedLabelColor = MaterialTheme.colorScheme.onPrimaryContainer,
                                selectedLeadingIconColor = MaterialTheme.colorScheme.onPrimaryContainer
                            )
                        )
                    }
                }
            }
        }

        // Status message card
        AnimatedVisibility(
            visible = serviceState.statusMessage.isNotBlank(),
            enter = expandVertically(tween(200)) + fadeIn(),
            exit = shrinkVertically(tween(160)) + fadeOut()
        ) {
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(14.dp),
                border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                colors = CardDefaults.cardColors(
                    containerColor = MaterialTheme.colorScheme.surfaceContainer
                )
            ) {
                Row(
                    modifier = Modifier.padding(14.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Icon(
                        Icons.Outlined.Hd,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.primary,
                        modifier = Modifier.size(20.dp)
                    )
                    Spacer(Modifier.width(10.dp))
                    Text(
                        serviceState.statusMessage,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurface
                    )
                }
            }
        }

        Spacer(Modifier.height(16.dp))
    }
}

@Composable
private fun ConnectionInfoCard(
    serviceState: ServiceState,
    copiedTag: String?,
    onCopy: (tag: String, text: String) -> Unit
) {
    val elevation by animateDpAsState(
        targetValue = if (serviceState.serverRunning) 1.dp else 0.dp,
        label = "cardElev"
    )

    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        colors = CardDefaults.cardColors(
            containerColor = MaterialTheme.colorScheme.surfaceContainer
        ),
        elevation = CardDefaults.cardElevation(defaultElevation = elevation)
    ) {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    "连接通道",
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold
                )
                if (copiedTag != null) {
                    Surface(
                        shape = RoundedCornerShape(8.dp),
                        color = MaterialTheme.colorScheme.primaryContainer
                    ) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp)
                        ) {
                            Icon(
                                Icons.Outlined.Check,
                                contentDescription = null,
                                modifier = Modifier.size(14.dp),
                                tint = MaterialTheme.colorScheme.onPrimaryContainer
                            )
                            Spacer(Modifier.width(4.dp))
                            Text(
                                "已复制",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onPrimaryContainer
                            )
                        }
                    }
                }
            }

            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(
                    Icons.Outlined.NetworkWifi,
                    contentDescription = null,
                    modifier = Modifier.size(18.dp),
                    tint = MaterialTheme.colorScheme.primary
                )
                Spacer(Modifier.width(8.dp))
                Text(
                    text = if (serviceState.localIps.isEmpty()) {
                        "Wi-Fi：未检测到局域网 IP"
                    } else {
                        "Wi-Fi：${serviceState.localIps.joinToString(" / ")}:${serviceState.port}"
                    },
                    style = MaterialTheme.typography.bodySmall,
                    fontFamily = FontFamily.Monospace,
                    modifier = Modifier.weight(1f)
                )
                IconButton(onClick = {
                    val ip = serviceState.localIps.firstOrNull() ?: return@IconButton
                    onCopy("wifi", "$ip:${serviceState.port}")
                }) {
                    Icon(
                        if (copiedTag == "wifi") Icons.Outlined.Check else Icons.Outlined.ContentCopy,
                        contentDescription = "复制无线地址",
                        modifier = Modifier.size(18.dp),
                        tint = if (copiedTag == "wifi") MaterialTheme.colorScheme.primary
                        else MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically
            ) {
                val hasPin = serviceState.serverRunning && serviceState.wifiPin.isNotEmpty()
                Icon(
                    Icons.Outlined.Lock,
                    contentDescription = null,
                    modifier = Modifier.size(18.dp),
                    tint = if (hasPin) MaterialTheme.colorScheme.primary
                    else MaterialTheme.colorScheme.onSurfaceVariant
                )
                Spacer(Modifier.width(8.dp))
                if (hasPin) {
                    Row(
                        modifier = Modifier.weight(1f),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(
                            text = "Wi-Fi 配对码：",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurface
                        )
                        Surface(
                            shape = RoundedCornerShape(8.dp),
                            color = MaterialTheme.colorScheme.primaryContainer
                        ) {
                            Text(
                                text = serviceState.wifiPin,
                                style = MaterialTheme.typography.labelLarge,
                                fontFamily = FontFamily.Monospace,
                                fontWeight = FontWeight.Bold,
                                color = MaterialTheme.colorScheme.onPrimaryContainer,
                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp)
                            )
                        }
                    }
                    IconButton(onClick = { onCopy("pin", serviceState.wifiPin) }) {
                        Icon(
                            if (copiedTag == "pin") Icons.Outlined.Check else Icons.Outlined.ContentCopy,
                            contentDescription = "复制配对码",
                            modifier = Modifier.size(18.dp),
                            tint = if (copiedTag == "pin") MaterialTheme.colorScheme.primary
                            else MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                } else {
                    Text(
                        text = "Wi-Fi 配对码：启动推流服务后生成",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.weight(1f)
                    )
                }
            }

            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(
                    Icons.Outlined.Cable,
                    contentDescription = null,
                    modifier = Modifier.size(18.dp),
                    tint = MaterialTheme.colorScheme.primary
                )
                Spacer(Modifier.width(8.dp))
                Text(
                    text = "USB：端口 ${serviceState.port}（电脑端自动建链）",
                    style = MaterialTheme.typography.bodySmall,
                    fontFamily = FontFamily.Monospace,
                    modifier = Modifier.weight(1f)
                )
                IconButton(onClick = {
                    onCopy("usb", "adb forward tcp:${serviceState.port} tcp:${serviceState.port}")
                }) {
                    Icon(
                        if (copiedTag == "usb") Icons.Outlined.Check else Icons.Outlined.ContentCopy,
                        contentDescription = "复制 USB 命令",
                        modifier = Modifier.size(18.dp),
                        tint = if (copiedTag == "usb") MaterialTheme.colorScheme.primary
                        else MaterialTheme.colorScheme.onSurfaceVariant
                    )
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
                        Icon(
                            Icons.Outlined.CheckCircle,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.primary
                        )
                    }
                )
            }

            if (serviceState.clientAddress == null && serviceState.serverRunning) {
                AssistChip(
                    onClick = {},
                    label = { Text("监听端口 ${serviceState.port}，等待电脑连接") },
                    leadingIcon = {
                        Icon(Icons.Outlined.LinkOff, contentDescription = null)
                    }
                )
            }
        }
    }
}
