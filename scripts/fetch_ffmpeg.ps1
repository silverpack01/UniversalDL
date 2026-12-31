# Downloads the LGPL FFmpeg shared build used by the app.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/fetch_ffmpeg.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$dest = Join-Path $root "ffmpeg"
$zipPath = Join-Path $env:TEMP "universaldl-ffmpeg-lgpl.zip"

Write-Host "Looking up the latest BtbN LGPL build..." -ForegroundColor Cyan
$release = Invoke-RestMethod `
    -Uri "https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/latest" `
    -Headers @{ "User-Agent" = "UniversalDL-build" } `
    -TimeoutSec 60
$asset = $release.assets |
    Where-Object { $_.name -match "win64-lgpl-shared.*\.zip$" } |
    Sort-Object { $_.name } |
    Select-Object -Last 1
if (-not $asset) { throw "No win64-lgpl-shared asset found in the latest release" }

Write-Host "Downloading $($asset.name)..." -ForegroundColor Cyan
curl.exe -L --fail --silent --show-error -o $zipPath $asset.browser_download_url
if ($LASTEXITCODE -ne 0) { throw "Download failed" }

Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
try {
    New-Item -ItemType Directory -Force (Join-Path $dest "bin") | Out-Null
    $count = 0
    foreach ($entry in $zip.Entries) {
        if ($entry.FullName -match "/bin/(ffmpeg|ffprobe)\.exe$" -or $entry.FullName -match "/bin/[^/]+\.dll$") {
            $target = Join-Path (Join-Path $dest "bin") ([System.IO.Path]::GetFileName($entry.FullName))
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $true)
            $count++
        } elseif ($entry.FullName -match "/LICENSE\.txt$") {
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Join-Path $dest "LICENSE.txt"), $true)
        }
    }
} finally {
    $zip.Dispose()
    Remove-Item $zipPath -Force -ErrorAction SilentlyContinue
}

if (-not (Test-Path (Join-Path $dest "bin\ffmpeg.exe"))) { throw "ffmpeg.exe was not extracted" }
& (Join-Path $dest "bin\ffmpeg.exe") -hide_banner -version | Select-Object -First 1
Write-Host "Extracted $count FFmpeg files into $dest\bin" -ForegroundColor Green
