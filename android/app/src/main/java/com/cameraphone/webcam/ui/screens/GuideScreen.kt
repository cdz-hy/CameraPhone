package com.cameraphone.webcam.ui.screens

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.clickable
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
import androidx.compose.material.icons.outlined.Cable
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Computer
import androidx.compose.material.icons.outlined.ExpandLess
import androidx.compose.material.icons.outlined.ExpandMore
import androidx.compose.material.icons.outlined.LaptopChromebook
import androidx.compose.material.icons.outlined.NetworkWifi
import androidx.compose.material.icons.outlined.PhoneAndroid
import androidx.compose.material.icons.outlined.Security
import androidx.compose.material.icons.outlined.Terminal
import androidx.compose.material.icons.outlined.Troubleshoot
import androidx.compose.material.icons.outlined.Videocam
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

private data class GuideStep(
    val title: String,
    val body: String,
    val code: String? = null
)

private data class GuideSection(
    val id: String,
    val icon: ImageVector,
    val title: String,
    val summary: String,
    val steps: List<GuideStep>
)

@Composable
fun GuideScreen() {
    val sections = remember {
        listOf(
            GuideSection(
                id = "prep",
                icon = Icons.Outlined.Security,
                title = "准备工作",
                summary = "手机 App + 电脑端 EXE，无需装 OBS 也能用",
                steps = listOf(
                    GuideStep(
                        "1. 安装 Android 端",
                        "安装 CameraPhone APK，授予相机权限。通知权限用于前台服务保活。设置里可关闭「本地预览」以省电，不影响推流到电脑。"
                    ),
                    GuideStep(
                        "2. 安装电脑端",
                        "运行 CameraPhoneDesktop.exe（绿色版无需安装 Python）。首次启动会自动注册系统虚拟摄像头：CameraPhone Virtual Camera。"
                    ),
                    GuideStep(
                        "3. 可选：OBS Studio",
                        "若会议软件列表里没有 CameraPhone Virtual Camera，可改用 OBS Virtual Camera；一般情况下内置虚拟摄像头即可。"
                    )
                )
            ),
            GuideSection(
                id = "usb",
                icon = Icons.Outlined.Cable,
                title = "USB 有线连接（推荐）",
                summary = "延迟最低；电脑一键完成 adb 通道，无需手敲命令",
                steps = listOf(
                    GuideStep(
                        "1. 打开 USB 调试",
                        "设置 → 关于手机 → 连点「版本号」7 次 → 系统 → 开发者选项 → 打开「USB 调试」。"
                    ),
                    GuideStep(
                        "2. 连接并授权",
                        "数据线连接后，手机弹窗点「允许 USB 调试」（建议勾选始终允许）。"
                    ),
                    GuideStep(
                        "3. 手机启动服务",
                        "打开 CameraPhone → 启动服务。默认端口 8888；两端端口必须一致。"
                    ),
                    GuideStep(
                        "4. 电脑一键连接",
                        "电脑端选「USB 数据线」→ 点「一键连接（USB）」。软件会自动查找手机、建立 adb 转发通道并推流。"
                    ),
                    GuideStep(
                        "5. 出现端口占用时",
                        "若提示 Address already in use，新版电脑端会自动改用本机其它端口再连到手机 8888。若仍失败，可手动把电脑端端口改成 8899 等；手机监听端口不必改。"
                    ),
                    GuideStep(
                        "6. 手动排查（可选）",
                        "电脑终端可执行：",
                        code = "adb devices\nadb forward --list\nadb forward tcp:8888 tcp:8888"
                    )
                )
            ),
            GuideSection(
                id = "wifi",
                icon = Icons.Outlined.NetworkWifi,
                title = "无线 Wi-Fi 连接",
                summary = "同一局域网直连手机 IP；帧率建议 720p30",
                steps = listOf(
                    GuideStep(
                        "1. 同一网络",
                        "手机与电脑连同一 Wi-Fi。避免访客网络/AP 隔离。"
                    ),
                    GuideStep(
                        "2. 手机启动服务",
                        "启动服务后首页显示局域网 IP，例如 192.168.1.23:8888。"
                    ),
                    GuideStep(
                        "3. 电脑一键连接",
                        "电脑选「无线 Wi-Fi」，填手机 IP 与端口，点「一键连接」。Windows 防火墙若拦截请选择允许。"
                    ),
                    GuideStep(
                        "4. 卡顿时的参数",
                        "无线优先：均衡 720p、30FPS、画质 60–70。手机会在跟不上时自动再降画质。1080p 软编在部分机型上只有 8–15FPS，属正常。"
                    )
                )
            ),
            GuideSection(
                id = "sync",
                icon = Icons.Outlined.PhoneAndroid,
                title = "双端设置同步",
                summary = "画质 / 分辨率 / 摄像头自动对齐",
                steps = listOf(
                    GuideStep(
                        "自动同步",
                        "连接成功后，电脑端修改分辨率、帧率、画质、前后摄像头会立即推送到手机；手机端修改也会反馈到电脑界面。"
                    ),
                    GuideStep(
                        "连接时以谁为准",
                        "点「一键连接」时，以电脑端当前选择的参数开始推流，并写回手机设置。"
                    ),
                    GuideStep(
                        "本地预览省电",
                        "手机预览区右下角可开关本地预览。关闭后未推流时会停相机，推流时仍向电脑送画面。"
                    )
                )
            ),
            GuideSection(
                id = "apps",
                icon = Icons.Outlined.Computer,
                title = "在 OBS / 直播 / 会议软件中选用",
                summary = "全平台原生 DirectShow NV12 识别 CameraPhone Virtual Camera",
                steps = listOf(
                    GuideStep(
                        "OBS Studio / B站直播姬 / 抖音直播伴侣",
                        "添加「视频采集设备 / 摄像头」→ 设备选择「CameraPhone Virtual Camera」，分辨率选 1920×1080、帧率 60、视频格式 NV12（零转换最低延迟）。"
                    ),
                    GuideStep(
                        "腾讯会议 / 钉钉会议 / 飞书会议",
                        "设置 → 视频 → 摄像头 → 选择「CameraPhone Virtual Camera」。"
                    ),
                    GuideStep(
                        "微信 / QQ 视频通话",
                        "电脑端微信/QQ 设置 → 音视频通话 → 摄像头 → 选择「CameraPhone Virtual Camera」。"
                    ),
                    GuideStep(
                        "若列表未显示设备",
                        "在电脑端点击「管理员修复注册」完成系统级 (HKLM) 注册，随后完全退出并重开 OBS 或会议软件即可识别。"
                    )
                )
            ),
            GuideSection(
                id = "trouble",
                icon = Icons.Outlined.Troubleshoot,
                title = "故障排查",
                summary = "连不上、黑屏、卡顿、端口占用",
                steps = listOf(
                    GuideStep(
                        "USB：没有发现手机",
                        "确认已授权 USB 调试；换后置 USB 口/原装线；重新插拔；执行 adb devices 应显示 device。"
                    ),
                    GuideStep(
                        "USB：端口被占用",
                        "电脑端会自动尝试本机 8889/8899/18888 映射到手机服务端口。也可关闭其它投屏/调试软件后重试。"
                    ),
                    GuideStep(
                        "无线连不上",
                        "确认同一网段、互 ping 通；检查 Windows 防火墙；手机服务已启动且端口一致。"
                    ),
                    GuideStep(
                        "已连接但无画面 / 相机权限",
                        "授予相机权限；关闭其它占用相机的 App；保持 App 在前台（需要界面生命周期绑定 CameraX）。"
                    ),
                    GuideStep(
                        "OBS / 会议软件没有摄像头",
                        "电脑端点击「管理员修复注册」完成 HKLM 系统级注册，再完全退出并重启 OBS / 直播姬 / 会议软件。"
                    ),
                    GuideStep(
                        "画面卡顿 / 延迟高",
                        "强烈推荐使用 USB 数据线 + H.264 硬编（1080P 60FPS 端到端低延迟）；无线 Wi-Fi 建议 720p30 或 1080p30 + 8–12 Mbps。"
                    )
                )
            )
        )
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        Text(
            "连接指南",
            style = MaterialTheme.typography.headlineMedium,
            fontWeight = FontWeight.SemiBold
        )
        Text(
            "按顺序完成一次配置后，后续只需打开两端并连接即可。",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
        Spacer(Modifier.height(4.dp))

        sections.forEach { section ->
            ExpandableGuideCard(section)
        }

        Spacer(Modifier.height(24.dp))
    }
}

@Composable
private fun ExpandableGuideCard(section: GuideSection) {
    var expanded by remember(section.id) { mutableStateOf(false) }

    Card(
        modifier = Modifier
            .fillMaxWidth()
            .clickable { expanded = !expanded },
        shape = RoundedCornerShape(18.dp),
        colors = CardDefaults.cardColors(
            containerColor = MaterialTheme.colorScheme.surfaceContainer
        )
    ) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = MaterialTheme.colorScheme.primaryContainer
                ) {
                    Icon(
                        section.icon,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onPrimaryContainer,
                        modifier = Modifier.padding(10.dp)
                    )
                }
                Spacer(Modifier.width(12.dp))
                Column(Modifier.weight(1f)) {
                    Text(
                        section.title,
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold
                    )
                    Text(
                        section.summary,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                Icon(
                    if (expanded) Icons.Outlined.ExpandLess else Icons.Outlined.ExpandMore,
                    contentDescription = if (expanded) "收起" else "展开"
                )
            }

            AnimatedVisibility(
                visible = expanded,
                enter = expandVertically() + fadeIn(),
                exit = shrinkVertically() + fadeOut()
            ) {
                Column(
                    modifier = Modifier.padding(top = 16.dp),
                    verticalArrangement = Arrangement.spacedBy(14.dp)
                ) {
                    section.steps.forEach { step ->
                        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text(
                                step.title,
                                style = MaterialTheme.typography.titleSmall,
                                fontWeight = FontWeight.Medium
                            )
                            Text(
                                step.body,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                            step.code?.let { code ->
                                Surface(
                                    shape = RoundedCornerShape(10.dp),
                                    color = MaterialTheme.colorScheme.surfaceContainerHighest
                                ) {
                                    Text(
                                        code,
                                        modifier = Modifier.padding(12.dp),
                                        fontFamily = FontFamily.Monospace,
                                        style = MaterialTheme.typography.bodySmall
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
