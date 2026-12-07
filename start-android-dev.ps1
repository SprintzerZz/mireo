<#
.SYNOPSIS
    One-click launcher for Personal Agent local Android Emulator testing.
    Starts agent-server (port 8000) and PersonalAgent_API34 Android 14 Emulator.
#>
$ErrorActionPreference = "Stop"

$env:ANDROID_HOME      = "D:\Dev\Android\Sdk"
$env:ANDROID_SDK_ROOT  = "D:\Dev\Android\Sdk"
$env:ANDROID_USER_HOME = "D:\Dev\Android\.android"
$env:ANDROID_AVD_HOME  = "D:\Dev\Android\.android\avd"
$env:GRADLE_USER_HOME  = "D:\Dev\Android\.gradle"
$env:PUB_CACHE         = "D:\Dev\flutter-pub-cache"
$env:Path              = "D:\Dev\Android\Sdk\emulator\lib64\qt\lib;D:\Dev\Android\Sdk\emulator\lib64;D:\Dev\Android\Sdk\emulator;D:\Dev\flutter\bin;D:\Dev\Android\Sdk\platform-tools;D:\Dev\Android\Sdk\cmdline-tools\latest\bin;$env:Path"

Write-Host "[1/3] Starting agent-server on http://0.0.0.0:8000 ..." -ForegroundColor Cyan
$agentServerDir = Join-Path $PSScriptRoot "agent-server"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$agentServerDir'; uv run uvicorn app.main:app --host 0.0.0.0 --port 8000"

Write-Host "[2/3] Launching Android 14 Emulator (PersonalAgent_API34) ..." -ForegroundColor Cyan
Start-Process -FilePath "D:\Dev\Android\Sdk\emulator\emulator.exe" -WorkingDirectory "D:\Dev\Android\Sdk\emulator" -ArgumentList "-avd", "PersonalAgent_API34", "-no-snapshot", "-gpu", "angle_indirect", "-feature", "-Vulkan"

Write-Host "[3/3] Waiting for emulator to finish booting..." -ForegroundColor Cyan
& "D:\Dev\Android\Sdk\platform-tools\adb.exe" wait-for-device
while (((& "D:\Dev\Android\Sdk\platform-tools\adb.exe" shell getprop sys.boot_completed 2>$null) -join "").Trim() -ne "1") {
    Start-Sleep -Seconds 2
}

Write-Host "Emulator is ready! Launching Flutter app (hot reload enabled)..." -ForegroundColor Green
Set-Location (Join-Path $PSScriptRoot "agent-app")
& "D:\Dev\flutter\bin\flutter.bat" run -d emulator-5554 --dart-define=API_BASE_URL=http://10.0.2.2:8000
