package com.cameraphone.webcam.ui.theme

import android.app.Activity
import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.core.view.WindowCompat

private val LightColors = lightColorScheme(
    primary = md_primaryLight,
    onPrimary = md_onPrimaryLight,
    primaryContainer = md_primaryContainerLight,
    onPrimaryContainer = md_onPrimaryContainerLight,
    secondary = md_secondaryLight,
    onSecondary = md_onSecondaryLight,
    secondaryContainer = md_secondaryContainerLight,
    onSecondaryContainer = md_onSecondaryContainerLight,
    tertiary = md_tertiaryLight,
    onTertiary = md_onTertiaryLight,
    tertiaryContainer = md_tertiaryContainerLight,
    onTertiaryContainer = md_onTertiaryContainerLight,
    error = md_errorLight,
    onError = md_onErrorLight,
    errorContainer = md_errorContainerLight,
    onErrorContainer = md_onErrorContainerLight,
    background = md_backgroundLight,
    onBackground = md_onBackgroundLight,
    surface = md_surfaceLight,
    onSurface = md_onSurfaceLight,
    surfaceVariant = md_surfaceVariantLight,
    onSurfaceVariant = md_onSurfaceVariantLight,
    outline = md_outlineLight,
    outlineVariant = md_outlineVariantLight,
    surfaceContainer = md_surfaceContainerLight,
    surfaceContainerHigh = md_surfaceContainerHighLight,
    surfaceContainerHighest = md_surfaceContainerHighestLight
)

private val DarkColors = darkColorScheme(
    primary = md_primaryDark,
    onPrimary = md_onPrimaryDark,
    primaryContainer = md_primaryContainerDark,
    onPrimaryContainer = md_onPrimaryContainerDark,
    secondary = md_secondaryDark,
    onSecondary = md_onSecondaryDark,
    secondaryContainer = md_secondaryContainerDark,
    onSecondaryContainer = md_onSecondaryContainerDark,
    tertiary = md_tertiaryDark,
    onTertiary = md_onTertiaryDark,
    tertiaryContainer = md_tertiaryContainerDark,
    onTertiaryContainer = md_onTertiaryContainerDark,
    error = md_errorDark,
    onError = md_onErrorDark,
    errorContainer = md_errorContainerDark,
    onErrorContainer = md_onErrorContainerDark,
    background = md_backgroundDark,
    onBackground = md_onBackgroundDark,
    surface = md_surfaceDark,
    onSurface = md_onSurfaceDark,
    surfaceVariant = md_surfaceVariantDark,
    onSurfaceVariant = md_onSurfaceVariantDark,
    outline = md_outlineDark,
    outlineVariant = md_outlineVariantDark,
    surfaceContainer = md_surfaceContainerDark,
    surfaceContainerHigh = md_surfaceContainerHighDark,
    surfaceContainerHighest = md_surfaceContainerHighestDark
)

@Composable
fun CameraPhoneTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    dynamicColor: Boolean = false,
    content: @Composable () -> Unit
) {
    val colorScheme = when {
        dynamicColor && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S -> {
            val context = LocalContext.current
            if (darkTheme) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
        }
        darkTheme -> DarkColors
        else -> LightColors
    }

    val view = LocalView.current
    if (!view.isInEditMode) {
        SideEffect {
            val window = (view.context as Activity).window
            window.statusBarColor = colorScheme.surface.toArgb()
            window.navigationBarColor = colorScheme.surface.toArgb()
            WindowCompat.getInsetsController(window, view).isAppearanceLightStatusBars = !darkTheme
            WindowCompat.getInsetsController(window, view).isAppearanceLightNavigationBars = !darkTheme
        }
    }

    MaterialTheme(
        colorScheme = colorScheme,
        content = content
    )
}
