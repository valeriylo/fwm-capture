<#
.SYNOPSIS
Build CSBS one-dir Windows x64 application, ZIP, and optional Inno Setup installer.
.DESCRIPTION
Requires Windows 10/11 x64, CPython 3.10 x64, Node/npm, and Inno Setup 6.3+.
The optional WebView2Installer must be Microsoft's signed x64 Evergreen Standalone
offline installer, supplied before building. GenTL camera drivers stay external.
#>
[CmdletBinding()]
param(
    [string]$PythonExe = 'python',
    [string]$Version = '',
    [string]$OutputDir = '',
    [string]$IsccPath = '',
    [string]$WebView2Installer = '',
    [switch]$SkipInstaller,
    [switch]$SkipSelfTest
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem) {
    throw 'Build CSBS on Windows 10/11 x64. Cross-compiling with PyInstaller is not supported.'
}
$ProjectDir = Split-Path -Parent $PSScriptRoot
if (-not $Version) {
    # shared/version.py is the one place for the version.
    $VersionMatch = Select-String -LiteralPath (Join-Path $ProjectDir 'shared\version.py') -Pattern 'APP_VERSION = "([^"]+)"'
    if (-not $VersionMatch) { throw 'APP_VERSION not found in shared\version.py' }
    $Version = $VersionMatch.Matches[0].Groups[1].Value
}
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "Version must be MAJOR.MINOR.PATCH, got '$Version'" }
if (-not $OutputDir) { $OutputDir = Join-Path $ProjectDir 'dist\windows' }
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
$WorkDir = Join-Path $ProjectDir 'build\windows'
$AppDir = Join-Path $OutputDir 'CSBS'

function Invoke-Checked {
    param([string]$Command, [string[]]$Arguments)
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Command failed with exit code $LASTEXITCODE" }
}

function Require-File {
    param([string]$RelativePath)
    $Path = Join-Path $AppDir $RelativePath
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Missing bundled file: $RelativePath" }
}

Push-Location $ProjectDir
try {
    Invoke-Checked $PythonExe @('-c', "import sys,struct,platform; assert sys.platform=='win32' and sys.version_info[:2]==(3,10) and struct.calcsize('P')==8 and platform.machine().lower()=='amd64', 'CPython 3.10 x64 required'")
    if ($WebView2Installer) {
        $WebView2Installer = (Resolve-Path -LiteralPath $WebView2Installer).Path
        $Signature = Get-AuthenticodeSignature -LiteralPath $WebView2Installer
        if ($Signature.Status -ne 'Valid' -or $Signature.SignerCertificate.Subject -notmatch 'Microsoft Corporation') {
            throw 'WebView2Installer must have a valid Microsoft Authenticode signature.'
        }
        if ((Get-Item -LiteralPath $WebView2Installer).Length -lt 20MB) {
            throw 'Supply the full x64 Evergreen Standalone offline installer, not the small download bootstrapper.'
        }
    }
    New-Item -ItemType Directory -Force -Path $WorkDir, $OutputDir | Out-Null
    $VenvDir = Join-Path $WorkDir 'venv'
    $BuildPython = Join-Path $VenvDir 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $BuildPython)) {
        Invoke-Checked $PythonExe @('-m', 'venv', $VenvDir)
    }
    Invoke-Checked $BuildPython @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-cache-dir', '-r', 'requirements-windows.txt')
    Invoke-Checked 'npm.cmd' @('--prefix', 'frontend', 'ci')
    Invoke-Checked 'npm.cmd' @('--prefix', 'frontend', 'run', 'build')
    Invoke-Checked $BuildPython @('scripts/windows_icon.py')
    $OldVersion = $env:CSBS_WINDOWS_VERSION
    $OldCache = $env:PYINSTALLER_CONFIG_DIR
    try {
        $env:CSBS_WINDOWS_VERSION = $Version
        $env:PYINSTALLER_CONFIG_DIR = Join-Path $WorkDir 'cache'
        Invoke-Checked $BuildPython @('-m', 'PyInstaller', '--noconfirm', '--clean', '--distpath', $OutputDir,
            '--workpath', (Join-Path $WorkDir 'work'), 'packaging/windows.spec')
    } finally {
        $env:CSBS_WINDOWS_VERSION = $OldVersion
        $env:PYINSTALLER_CONFIG_DIR = $OldCache
    }
    foreach ($File in @('CSBS.exe', '_internal\calib.json', '_internal\frontend\dist\index.html',
        '_internal\data\calibration\default\build_params.json', '_internal\imagingcontrol4\ic4core.dll',
        '_internal\data\calibration\stage\CE5FB902E1A4F7.json',
        '_internal\imagingcontrol4\ic4gui.dll', '_internal\pythonnet\runtime\Python.Runtime.dll',
        '_internal\clr_loader\ffi\dlls\amd64\ClrLoader.dll',
        '_internal\webview\lib\Microsoft.Web.WebView2.Core.dll',
        '_internal\webview\lib\Microsoft.Web.WebView2.WinForms.dll',
        '_internal\webview\lib\runtimes\win-x64\native\WebView2Loader.dll')) { Require-File $File }
    # Bluetooth LE slider: the WinRT extension modules bleak needs on Windows.
    foreach ($Module in @('_winrt', '_winrt_windows_devices_bluetooth', '_winrt_windows_devices_bluetooth_advertisement',
        '_winrt_windows_devices_bluetooth_genericattributeprofile', '_winrt_windows_devices_enumeration',
        '_winrt_windows_foundation', '_winrt_windows_storage_streams')) {
        $Found = @(Get-ChildItem -LiteralPath (Join-Path $AppDir '_internal') -Recurse -File -Filter "$Module.*.pyd")
        if ($Found.Count -lt 1) { throw "Missing bundled Bluetooth module: $Module" }
    }
    $FFmpeg = @(Get-ChildItem -LiteralPath (Join-Path $AppDir '_internal\imageio_ffmpeg\binaries') -Filter '*.exe')
    if ($FFmpeg.Count -ne 1) { throw 'Expected exactly one bundled Windows FFmpeg executable.' }
    Invoke-Checked ($FFmpeg[0].FullName) @('-version')
    $SelfTest = [ordered]@{ status = 'skipped'; report = $null }
    if (-not $SkipSelfTest) {
        $TestDir = Join-Path $WorkDir ('self-test-' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $TestDir | Out-Null
        $TestReport = Join-Path $TestDir 'report.json'
        $DataDir = Join-Path $TestDir 'data'
        $Process = Start-Process -FilePath (Join-Path $AppDir 'CSBS.exe') -ArgumentList @(
            '--data-dir', ('"' + $DataDir + '"'), '--self-test', ('"' + $TestReport + '"')) -Wait -PassThru
        if (-not (Test-Path -LiteralPath $TestReport)) { throw "Packaged self-test returned $($Process.ExitCode) without a report." }
        $Report = Get-Content -LiteralPath $TestReport -Encoding UTF8 -Raw | ConvertFrom-Json
        if ($Process.ExitCode -ne 0 -or -not $Report.ok) {
            throw "Packaged self-test failed. Report: $TestReport`n$($Report.error)"
        }
        $ReportPath = Join-Path $OutputDir 'self-test-report.json'
        Copy-Item -LiteralPath $TestReport -Destination $ReportPath -Force
        $SelfTest = [ordered]@{ status = 'passed'; report = $ReportPath }
    }
    $ZipPath = Join-Path $OutputDir 'CSBS-Windows-x64.zip'
    Compress-Archive -LiteralPath $AppDir -DestinationPath $ZipPath -Force
    Invoke-Checked $BuildPython @('-c', "import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert z.testzip() is None, 'ZIP CRC verification failed'; z.close()", $ZipPath)
    $Artifacts = @($ZipPath)
    if (-not $SkipInstaller) {
        if (-not $IsccPath) {
            $Compiler = Get-Command 'ISCC.exe' -ErrorAction SilentlyContinue
            if ($Compiler) { $IsccPath = $Compiler.Source }
            else { $IsccPath = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe' }
        }
        if (-not (Test-Path -LiteralPath $IsccPath)) { throw 'Inno Setup 6.3+ ISCC.exe is required. Set -IsccPath or use -SkipInstaller.' }
        $InstallerArgs = @("/DAppVersion=$Version", "/DBuildDir=$AppDir", "/DOutputDir=$OutputDir",
            ('/DIconFile=' + (Join-Path $WorkDir 'CSBS.ico')))
        if ($WebView2Installer) { $InstallerArgs += "/DWebView2Installer=$WebView2Installer" }
        Invoke-Checked $IsccPath ($InstallerArgs + @('packaging/windows-installer.iss'))
        $Artifacts += Join-Path $OutputDir "CSBS-$Version-Windows-x64-Setup.exe"
    }
    $VersionsJson = & $BuildPython -c "import json,importlib.metadata as m; print(json.dumps({p:m.version(p) for p in ['numpy','opencv-python-headless','tifffile','imageio-ffmpeg','imagingcontrol4','pythonnet','clr-loader','pywebview','pyinstaller','bleak','winrt-runtime']}))"
    if ($LASTEXITCODE -ne 0) { throw 'Could not read build dependency versions.' }
    $Manifest = [ordered]@{
        version = $Version; platform = 'Windows 10/11 x64'; layout = 'PyInstaller one-dir'
        application = (Join-Path $AppDir 'CSBS.exe'); user_data = '%LOCALAPPDATA%\CSBS'
        application_bytes = (Get-ChildItem -LiteralPath $AppDir -Recurse -File | Measure-Object -Property Length -Sum).Sum
        dependencies = ($VersionsJson | ConvertFrom-Json); self_test = $SelfTest
        prerequisites = @('Microsoft .NET Framework 4.6.2+', 'Microsoft Edge WebView2 Evergreen Runtime',
            'Official Imaging Source IC4 GenTL driver for camera capture, installed separately')
        webview2_offline_installer_embedded = (-not $SkipInstaller -and [bool]$WebView2Installer)
        artifacts = @($Artifacts | ForEach-Object { [ordered]@{
            file = $_; bytes = (Get-Item -LiteralPath $_).Length; sha256 = (Get-FileHash -LiteralPath $_ -Algorithm SHA256).Hash.ToLower()
        } })
    }
    $Manifest | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $OutputDir 'build-manifest.json') -Encoding UTF8
    Write-Host "Application: $(Join-Path $AppDir 'CSBS.exe')"
    foreach ($Artifact in $Artifacts) { Write-Host "Artifact: $Artifact" }
    Write-Host "Self-test: $($SelfTest.status). Camera acquisition and native GUI need separate Windows validation."
} finally {
    Pop-Location
}
