# Removes unused Qt modules and optional Python packages from dist\UniversalDL.
# Run automatically by build.ps1 after PyInstaller.

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$internal = Join-Path $root "dist\UniversalDL\_internal"
$qt = Join-Path $internal "PySide6"
if (-not (Test-Path $qt)) { throw "PyInstaller output not found: $qt" }

$keepQt = @(
    "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Network.dll",
    "Qt6WebChannel.dll", "Qt6WebEngineCore.dll", "Qt6WebEngineWidgets.dll",
    "Qt6PrintSupport.dll", "Qt6Positioning.dll", "Qt6OpenGL.dll",
    "Qt6OpenGLWidgets.dll", "Qt6Quick.dll", "Qt6Qml.dll", "Qt6QuickWidgets.dll",
    "Qt6QmlModels.dll", "Qt6QmlMeta.dll", "Qt6QmlWorkerScript.dll",
    "Qt6QmlNetwork.dll", "Qt6QmlCore.dll", "Qt6Svg.dll", "Qt6Concurrent.dll",
    "Qt6WebEngineQuick.dll", "Qt6Pdf.dll", "Qt6ShaderTools.dll",
    "Qt6QuickShapes.dll", "Qt6QuickLayouts.dll", "Qt6QuickEffects.dll"
)
Get-ChildItem $qt -Filter "Qt6*.dll" -File | Where-Object { $_.Name -notin $keepQt } |
    Remove-Item -Force

# Keep only the QML trees QtWebEngine actually uses.
$keepQml = @("QtWebEngine", "QtQml", "QtQuick", "QtCore", "QtNetwork", "QtWebChannel", "QtPositioning")
Get-ChildItem (Join-Path $qt "qml") -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -notin $keepQml } | Remove-Item -Recurse -Force

# Keep English WebEngine locales only.
$locales = Join-Path $qt "translations\qtwebengine_locales"
if (Test-Path $locales) {
    Get-ChildItem $locales -File | Where-Object { $_.Name -notin @("en-US.pak", "en-GB.pak") } |
        Remove-Item -Force
}
Get-ChildItem (Join-Path $qt "translations") -Filter "qtbase_*.qm" -File -ErrorAction SilentlyContinue |
    Remove-Item -Force
Get-ChildItem (Join-Path $qt "translations") -Filter "*.qm" -File -Recurse -ErrorAction SilentlyContinue |
    Remove-Item -Force
Get-ChildItem (Join-Path $qt "plugins\qmltooling") -File -Recurse -ErrorAction SilentlyContinue |
    Remove-Item -Force

# Debug/devtools Chromium resources are not needed in a release build.
$resources = Join-Path $qt "resources"
if (Test-Path $resources) {
    Get-ChildItem $resources -File | Where-Object {
        $_.Name -like "*.debug.*" -or $_.Name -like "*devtools*"
    } | Remove-Item -Force
}

# Optional packages pulled in by PyInstaller analysis but not used at runtime.
$dropPackages = @(
    "numpy", "numpy.libs", "PIL", "gevent", "greenlet", "zope_interface-8.6.dist-info",
    "jnius", "Pythonwin", "win32", "win32com", "win32comext", "pywin32_system32",
    "wmi", "secretstorage", "psutil", "yaml", "mutagen", "Crypto"
)
foreach ($name in $dropPackages) {
    $path = Join-Path $internal $name
    if (Test-Path $path) { Remove-Item $path -Recurse -Force }
}

# PyInstaller also copies the FFmpeg DLLs to the package root because it sees
# them next to ffmpeg.exe. The app only uses ffmpeg\bin, so remove duplicates.
$dropRoot = @(
    "avcodec-63.dll", "avdevice-63.dll", "avfilter-12.dll", "avformat-63.dll",
    "avutil-61.dll", "swresample-7.dll", "swscale-10.dll"
)
foreach ($name in $dropRoot) {
    $path = Join-Path $internal $name
    if (Test-Path $path) { Remove-Item $path -Force }
}

$total = (Get-ChildItem (Join-Path $root "dist\UniversalDL") -Recurse -File | Measure-Object Length -Sum).Sum
Write-Host ("Pruned build: {0:N1} MB" -f ($total / 1MB)) -ForegroundColor Green
