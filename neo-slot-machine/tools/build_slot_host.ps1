# Builds the host slot_renderer frame dumper (sim/slot_host_dump.cpp + src/slot_renderer.cpp)
# using MSVC so we can render literal ESP32-S3 RGB565 frames on Windows and compare
# them side-by-side against the WebGL mockup.
#
# Usage: powershell -File tools/build_slot_host.ps1
# Output: sim/build/slot_host_dump.exe

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$vcvars = "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
if (-not (Test-Path $vcvars)) {
    throw "vcvars64.bat not found at $vcvars -- install Visual Studio Build Tools with the C++ workload."
}

$buildDir = Join-Path $root "sim\build"
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null

$sources = @(
    (Join-Path $root "src\slot_renderer.cpp"),
    (Join-Path $root "sim\slot_host_dump.cpp")
) -join " "

$cmd = "call `"$vcvars`" >nul && cd /d `"$buildDir`" && cl /nologo /EHsc /std:c++17 /O2 /D_CRT_SECURE_NO_WARNINGS $sources /Fe:slot_host_dump.exe"
& $env:ComSpec /c $cmd
if ($LASTEXITCODE -ne 0) { throw "slot_host_dump build failed (exit $LASTEXITCODE)" }
Write-Host "Built $buildDir\slot_host_dump.exe"
