# Downloads the QuickJS runtime used for YouTube's JavaScript challenges.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/fetch_qjs.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$dest = Join-Path $root "js"
New-Item -ItemType Directory -Force $dest | Out-Null

Write-Host "Looking up the latest QuickJS-ng release..." -ForegroundColor Cyan
$release = Invoke-RestMethod `
    -Uri "https://api.github.com/repos/quickjs-ng/quickjs/releases/latest" `
    -Headers @{ "User-Agent" = "UniversalDL-build" } `
    -TimeoutSec 60
$asset = $release.assets |
    Where-Object { $_.name -eq "qjs-windows-x86_64.exe" } |
    Select-Object -First 1
if (-not $asset) { throw "No qjs-windows-x86_64.exe asset found in the latest release" }

$target = Join-Path $dest "qjs.exe"
Write-Host "Downloading $($asset.name)..." -ForegroundColor Cyan
curl.exe -L --fail --silent --show-error -o $target $asset.browser_download_url
if ($LASTEXITCODE -ne 0) { throw "Download failed" }

$version = (& $target --help 2>&1 | Select-Object -First 1)
if ($version -notmatch "QuickJS") { throw "Downloaded file is not a working QuickJS runtime" }
Write-Host "$version -> $target" -ForegroundColor Green
