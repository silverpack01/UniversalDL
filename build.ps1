# Builds the portable app and (if Inno Setup is installed) the installer.
# Usage:  powershell -ExecutionPolicy Bypass -File build.ps1
#         powershell -ExecutionPolicy Bypass -File build.ps1 -SkipInstaller

param(
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$python = Join-Path $root "..\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

$version = (& $python -c "import sys; sys.path.insert(0, r'$root'); from app import __version__; print(__version__)").Trim()
if (-not $version) { throw "Could not read the app version" }
Write-Host "Building UniversalDL $version" -ForegroundColor Cyan

Push-Location $root
try {
    if (-not (Test-Path (Join-Path $root "ffmpeg\bin\ffmpeg.exe"))) {
        & (Join-Path $root "scripts\fetch_ffmpeg.ps1")
    }
    if (-not (Test-Path (Join-Path $root "js\qjs.exe"))) {
        & (Join-Path $root "scripts\fetch_qjs.ps1")
    }

    & $python -m compileall -q app UniversalDL.py
    if ($LASTEXITCODE -ne 0) { throw "Python compile failed" }

    if (Test-Path "build") { Remove-Item "build" -Recurse -Force }
    if (Test-Path "dist") { Remove-Item "dist" -Recurse -Force }

    & $python -m PyInstaller --noconfirm --clean UniversalDL.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

    & powershell -ExecutionPolicy Bypass -File (Join-Path $root "scripts\prune_build.ps1")

    $dist = Join-Path $root "dist\UniversalDL"
    foreach ($file in @("LICENSE.txt", "THIRD_PARTY_NOTICES.txt", "ADULT_CONTENT.txt", "README.md", "CHANGELOG.md")) {
        if (Test-Path $file) { Copy-Item $file (Join-Path $dist $file) -Force }
    }

    New-Item -ItemType Directory -Force (Join-Path $root "release") | Out-Null
    $portable = Join-Path $root "release\UniversalDL-$version-portable.zip"
    if (Test-Path $portable) { Remove-Item $portable -Force }
    # .NET ZipFile is faster and does not trip over transient file locks the
    # way Compress-Archive sometimes does.  Files go at the zip root.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $dist,
        $portable,
        [System.IO.Compression.CompressionLevel]::Optimal,
        $false
    )
    Write-Host "Portable build: $portable" -ForegroundColor Green

    if (-not $SkipInstaller) {
        $iscc = @(
            "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
            "C:\Program Files\Inno Setup 6\ISCC.exe",
            "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
        ) | Where-Object { Test-Path $_ } | Select-Object -First 1
        if ($iscc) {
            & $iscc (Join-Path $root "installer\UniversalDL.iss")
            if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
            Write-Host "Installer written to release\" -ForegroundColor Green
        } else {
            Write-Warning "Inno Setup 6 was not found. Install it from https://jrsoftware.org/isinfo.php and run build.ps1 again."
        }
    }

    $hashes = Get-ChildItem (Join-Path $root "release") -File |
        Where-Object { $_.Extension -in ".exe", ".zip" } |
        ForEach-Object { "{0}  {1}" -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower(), $_.Name }
    if ($hashes) {
        $hashes | Set-Content (Join-Path $root "release\SHA256SUMS.txt") -Encoding ASCII
        Write-Host "Checksums written to release\SHA256SUMS.txt" -ForegroundColor Green
    }
} finally {
    Pop-Location
}
