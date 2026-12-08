<#
.SYNOPSIS
    Sync precompiled arm64-v8a native inference libraries, Hexagon HTP DSP libraries,
    model manifest, and third-party licenses from Jimesarrice/Qwen4-Android-Stream
    into mireo-offline-app for building an all-in-one offline APK.

.DESCRIPTION
    Keeps the Mireo Git repository lightweight (synced .so binaries are gitignored).
    Supports either a local checkout (-SourceRepo) or automatic shallow clone from GitHub.

.EXAMPLE
    .\scripts\sync-qwen4-stream-libs.ps1
.EXAMPLE
    .\scripts\sync-qwen4-stream-libs.ps1 -SourceRepo "D:\src\Qwen4-Android-Stream"
.EXAMPLE
    .\scripts\sync-qwen4-stream-libs.ps1 -Clean
#>
param(
    [string]$SourceRepo = "",
    [string]$RepoUrl = "https://github.com/Jimesarrice/Qwen4-Android-Stream.git",
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$AppRoot = Split-Path -Parent $PSScriptRoot
$JniDir = Join-Path $AppRoot "android\app\src\main\jniLibs\arm64-v8a"
$AssetsDir = Join-Path $AppRoot "android\app\src\main\assets"
$DspDir = Join-Path $AssetsDir "dsp"
$LicenseDir = Join-Path $AssetsDir "licenses"

if ($Clean) {
    Write-Host "[mireo-offline] Cleaning synced Qwen4-Android-Stream native libraries..."
    foreach ($dir in @($JniDir, $DspDir, $LicenseDir)) {
        if (Test-Path $dir) {
            Remove-Item -Recurse -Force $dir
        }
    }
    $manifestPath = Join-Path $AssetsDir "qwen4_stream_model.json"
    if (Test-Path $manifestPath) {
        Remove-Item -Force $manifestPath
    }
    Write-Host "[mireo-offline] Clean complete."
    exit 0
}

$TempClone = ""
try {
    if ([string]::IsNullOrWhiteSpace($SourceRepo)) {
        $TempClone = Join-Path ([System.IO.Path]::GetTempPath()) ("qwen4-android-stream-" + [Guid]::NewGuid().ToString("N"))
        Write-Host "[mireo-offline] Shallow cloning $RepoUrl ..."
        git clone --depth 1 $RepoUrl $TempClone
        if ($LASTEXITCODE -ne 0) {
            throw "git clone failed with exit code $LASTEXITCODE"
        }
        $SourceRepo = $TempClone
    }

    $DistArm64 = Join-Path $SourceRepo "dist\arm64-v8a"
    $DistApp = Join-Path $SourceRepo "dist\app"
    $DistNpu = Join-Path $DistArm64 "npu"

    if (-not (Test-Path $DistArm64) -or -not (Test-Path (Join-Path $DistApp "libqwen4-service.so"))) {
        throw "Invalid Qwen4-Android-Stream directory: missing dist/arm64-v8a or dist/app/libqwen4-service.so in $SourceRepo"
    }

    New-Item -ItemType Directory -Force -Path $JniDir, $DspDir, $LicenseDir | Out-Null

    # 1. Core shared libraries (CPU variants + BigMoeOnEdge + llama.cpp + libc++_shared)
    Get-ChildItem -Path $DistArm64 -Filter "*.so" | ForEach-Object {
        Copy-Item -Force $_.FullName (Join-Path $JniDir $_.Name)
    }

    # 2. Isolated :inference JNI service library (matches dev.qwen4.streamchat.NpuService.serve)
    Copy-Item -Force (Join-Path $DistApp "libqwen4-service.so") (Join-Path $JniDir "libqwen4-service.so")

    # 3. Standalone CPU launcher binary packaged as .so so Android extracts it with +x
    $LauncherBin = Join-Path $DistArm64 "qwen4-stream"
    if (Test-Path $LauncherBin) {
        Copy-Item -Force $LauncherBin (Join-Path $JniDir "libqwen4-launcher.so")
    }

    # 4. Hexagon host module + v73/v75/v79/v81 DSP libraries
    $HexagonHost = Join-Path $DistNpu "libggml-hexagon.so"
    if (Test-Path $HexagonHost) {
        Copy-Item -Force $HexagonHost (Join-Path $JniDir "libqwen4-htp-host.so")
    }
    foreach ($ver in @(73, 75, 79, 81)) {
        $dspFile = Join-Path $DistNpu "libggml-htp-v$ver.so"
        if (Test-Path $dspFile) {
            Copy-Item -Force $dspFile (Join-Path $DspDir "libggml-htp-v$ver.so")
        }
    }

    # 5. Model manifest & third-party licenses
    $ModelJson = Join-Path $SourceRepo "model.json"
    if (Test-Path $ModelJson) {
        Copy-Item -Force $ModelJson (Join-Path $AssetsDir "qwen4_stream_model.json")
    }
    Get-ChildItem -Path (Join-Path $SourceRepo "dist") -Filter "*.txt" -ErrorAction SilentlyContinue | ForEach-Object {
        Copy-Item -Force $_.FullName (Join-Path $LicenseDir $_.Name)
    }

    $soCount = (Get-ChildItem -Path $JniDir -Filter "*.so").Count
    $dspCount = (Get-ChildItem -Path $DspDir -Filter "*.so").Count
    Write-Host "[mireo-offline] Synced $soCount arm64-v8a libraries into $JniDir and $dspCount Hexagon DSP libraries into $DspDir."
    Write-Host "[mireo-offline] You can now build an embedded-engine APK with: flutter build apk --release --target-platform android-arm64"
}
finally {
    if (-not [string]::IsNullOrWhiteSpace($TempClone) -and (Test-Path $TempClone)) {
        Remove-Item -Recurse -Force $TempClone -ErrorAction SilentlyContinue
    }
}
