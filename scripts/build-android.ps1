<#
.SYNOPSIS
  Build the debug APK of the JARVIS Android app.

.DESCRIPTION
  Builds the web UI, copies it into the Android project and runs Gradle. Java comes from JAVA_HOME or
  Android Studio's bundled runtime, the SDK from ANDROID_HOME or its default location; neither is
  changed outside this script. Output: mobile\android\app\build\outputs\apk\debug\app-debug.apk

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\build-android.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\build-android.ps1 -Install   # also adb install
#>
[CmdletBinding()]
param([string]$JavaHome, [string]$AndroidSdk, [switch]$Install)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
function Assert-Ok($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)" } }

function Get-JavaMajor($dir) {   # from the JDK's "release" file; 0 if unknown
    $line = Get-Content (Join-Path $dir 'release') -ErrorAction SilentlyContinue | Select-String '^JAVA_VERSION="(\d+)'
    if ($line) { [int]$line.Matches[0].Groups[1].Value } else { 0 }
}
# JAVA_HOME is used only if new enough (Gradle 9 needs a recent JDK; an old system Java is common).
if (-not $JavaHome -and $env:JAVA_HOME -and (Get-JavaMajor $env:JAVA_HOME) -ge 21) { $JavaHome = $env:JAVA_HOME }
if (-not $JavaHome) {
    $JavaHome = Get-ChildItem "$env:ProgramFiles\Android\Android Studio*\jbr" -Directory -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $JavaHome) { throw 'Java not found: install Android Studio or pass -JavaHome (JDK 21 or newer)' }
if (-not $AndroidSdk) { $AndroidSdk = $env:ANDROID_HOME }
if (-not $AndroidSdk) { $AndroidSdk = Join-Path $env:LOCALAPPDATA 'Android\Sdk' }
if (-not (Test-Path $AndroidSdk)) { throw "Android SDK not found: $AndroidSdk (pass -AndroidSdk)" }
$env:JAVA_HOME = $JavaHome          # this process only
$env:ANDROID_HOME = $AndroidSdk

foreach ($dir in 'ui', 'mobile') {
    Push-Location (Join-Path $repo $dir)
    try {
        if (-not (Test-Path node_modules)) { & npm.cmd install --no-audit --no-fund; Assert-Ok "npm install ($dir)" }
        if ($dir -eq 'ui') { & npm.cmd run build; Assert-Ok 'UI build' }
        else { & npx.cmd cap sync android; Assert-Ok 'cap sync' }
    } finally { Pop-Location }
}

$android = Join-Path $repo 'mobile\android'
$sdkLine = 'sdk.dir=' + $AndroidSdk.Replace('\', '\\').Replace(':', '\:')
Set-Content -Path (Join-Path $android 'local.properties') -Value $sdkLine -Encoding ascii
Push-Location $android
try { & .\gradlew.bat assembleDebug --no-daemon --console=plain -q; Assert-Ok 'Gradle build' } finally { Pop-Location }

$apk = Join-Path $android 'app\build\outputs\apk\debug\app-debug.apk'
Write-Host ("[build-android] APK: {0} ({1:N1} MB)" -f $apk, ((Get-Item $apk).Length / 1MB))
if ($Install) {
    & (Join-Path $AndroidSdk 'platform-tools\adb.exe') install -r $apk
    Assert-Ok 'adb install'
}
