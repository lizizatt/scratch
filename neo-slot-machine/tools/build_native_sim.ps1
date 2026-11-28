# Builds the native PC simulator (sim/sim_main.cpp) that runs the exact same
# screen-drawing and tap-counter code as the ESP32 firmware (src/scene.cpp,
# src/writelib.cpp), using MSVC since no other C++ toolchain is installed.
# Needs "Desktop development with C++" (Visual Studio Build Tools 2022).
#
# Usage: powershell -File tools/build_native_sim.ps1
# Output: sim/build/neoband_sim.exe

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$vcvars = "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
if (-not (Test-Path $vcvars)) {
    throw "vcvars64.bat not found at $vcvars -- install Visual Studio Build Tools with the C++ workload."
}

$buildDir = Join-Path $root "sim\build"
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null

$sources = @(
    (Join-Path $root "src\scene.cpp"),
    (Join-Path $root "src\writelib.cpp"),
    (Join-Path $root "sim\sim_main.cpp")
) -join " "

$cmd = "call `"$vcvars`" >nul && cd /d `"$buildDir`" && cl /nologo /EHsc /std:c++17 /O2 $sources /Fe:neoband_sim.exe"
& $env:ComSpec /c $cmd
if ($LASTEXITCODE -ne 0) { throw "native sim build failed (exit $LASTEXITCODE)" }
Write-Host "Built $buildDir\neoband_sim.exe"
