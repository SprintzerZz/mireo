<#
.SYNOPSIS
    One-click full-stack launcher for anyujia + Personal Agent Android Emulator linkage.
#>
$ErrorActionPreference = "Stop"

$env:JAVA_HOME         = "D:\DownLoad\Java\JDK17_temurin\jdk-17.0.20+8"
$env:ANDROID_HOME      = "D:\Dev\Android\Sdk"
$env:ANDROID_SDK_ROOT  = "D:\Dev\Android\Sdk"
$env:ANDROID_USER_HOME = "D:\Dev\Android\.android"
$env:ANDROID_AVD_HOME  = "D:\Dev\Android\.android\avd"
$env:GRADLE_USER_HOME  = "D:\Dev\Android\.gradle"
$env:PUB_CACHE         = "D:\Dev\flutter-pub-cache"
$env:Path              = "D:\Dev\Android\Sdk\emulator\lib64\qt\lib;D:\Dev\Android\Sdk\emulator\lib64;D:\Dev\Android\Sdk\emulator;D:\Dev\flutter\bin;D:\Dev\Android\Sdk\platform-tools;D:\Dev\Android\Sdk\cmdline-tools\latest\bin;$env:JAVA_HOME\bin;$env:Path"

function Start-EncodedPowerShell([string]$ScriptText) {
    $bytes = [System.Text.Encoding]::Unicode.GetBytes($ScriptText)
    $encoded = [Convert]::ToBase64String($bytes)
    Start-Process powershell -ArgumentList "-NoExit", "-EncodedCommand", $encoded
}

$listen8888 = Get-NetTCPConnection -LocalPort 8888 -State Listen -ErrorAction SilentlyContinue
if ($listen8888) {
    Write-Host "[1/4] anyujia backend (:8888) is already running, skipping." -ForegroundColor Yellow
} else {
    Write-Host "[1/4] Starting anyujia backend (im-platform :8888, OPEN_PLATFORM_ENABLED=true) ..." -ForegroundColor Green
    $anyujiaBackendDir = if ($env:ANYUJIA_BACKEND_DIR) { $env:ANYUJIA_BACKEND_DIR } else { Join-Path (Split-Path $PSScriptRoot -Parent) "anyujia" }
    $anyujiaCmd = @"
`$env:JAVA_HOME = 'D:\DownLoad\Java\JDK17_temurin\jdk-17.0.20+8'
`$env:Path = "`$env:JAVA_HOME\bin;`$env:Path"
`$env:OPEN_PLATFORM_ENABLED = 'true'
`$env:OPEN_PLATFORM_WEBHOOK_URL = 'http://127.0.0.1:8000/api/v1/webhooks/boxim'
`$env:OPEN_PLATFORM_WEBHOOK_SECRET = 'dev-boxim-webhook-secret'
`$env:SPRING_DATA_REDIS_PASSWORD = '123456'
`$env:SPRING_KAFKA_LISTENER_AUTO_STARTUP = 'false'
`$env:LOGGING_LEVEL_ORG_APACHE_KAFKA = 'ERROR'
mvn -f '$anyujiaBackendDir\pom.xml' -pl im-platform spring-boot:run
"@
    Start-EncodedPowerShell $anyujiaCmd
}

$listen8000 = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($listen8000) {
    Write-Host "[2/4] Personal Agent backend (:8000) is already running, skipping." -ForegroundColor Yellow
} else {
    Write-Host "[2/4] Starting Personal Agent backend (agent-server :8000) ..." -ForegroundColor Cyan
    $agentServerDir = Join-Path $PSScriptRoot "agent-server"
    $agentCmd = @"
Set-Location '$agentServerDir'
`$env:BOXIM_BASE_URL = 'http://127.0.0.1:8888'
`$env:BOXIM_OAUTH_AUTHORIZE_URL = 'anyujia://oauth/authorize'
`$env:BOXIM_OAUTH_WEB_CONSENT_URL = 'http://10.0.2.2:8888/open/oauth/consent'
`$env:BOXIM_WEBHOOK_SECRET = 'dev-boxim-webhook-secret'
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
"@
    Start-EncodedPowerShell $agentCmd
}

$devs = (& "D:\Dev\Android\Sdk\platform-tools\adb.exe" devices) -join "`n"
if ($devs -notmatch "emulator-\d+\s+device") {
    Write-Host "[3/4] Launching Android 14 Emulator (PersonalAgent_API34) ..." -ForegroundColor Cyan
    Start-Process -FilePath "D:\Dev\Android\Sdk\emulator\emulator.exe" -WorkingDirectory "D:\Dev\Android\Sdk\emulator" -ArgumentList "-avd", "PersonalAgent_API34", "-no-snapshot", "-gpu", "angle_indirect", "-feature", "-Vulkan"
    & "D:\Dev\Android\Sdk\platform-tools\adb.exe" wait-for-device
    while (((& "D:\Dev\Android\Sdk\platform-tools\adb.exe" shell getprop sys.boot_completed 2>$null) -join "").Trim() -ne "1") {
        Start-Sleep -Seconds 2
    }
} else {
    Write-Host "[3/4] Android Emulator already online." -ForegroundColor Cyan
}

Write-Host "[4/4] Installing anyujia + Personal Agent APKs onto emulator ..." -ForegroundColor Green
& "D:\Dev\Android\Sdk\platform-tools\adb.exe" install -r (Join-Path $PSScriptRoot "anyujia-app\build\app\outputs\flutter-apk\app-debug.apk")
& "D:\Dev\Android\Sdk\platform-tools\adb.exe" install -r (Join-Path $PSScriptRoot "agent-app\build\app\outputs\flutter-apk\app-debug.apk")
& "D:\Dev\Android\Sdk\platform-tools\adb.exe" shell am start -n com.personalagent.personal_agent_app/.MainActivity

Write-Host "All ready! Both 'anyujia' and 'Personal Agent' are installed and linked." -ForegroundColor Green
