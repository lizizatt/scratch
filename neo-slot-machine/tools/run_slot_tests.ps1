# Compiles and runs the SlotGame state machine & NeoBand write-safety tests.
# Usage: powershell -File tools/run_slot_tests.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$vcvars = "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
if (-not (Test-Path $vcvars)) {
    throw "vcvars64.bat not found at $vcvars"
}

$buildDir = Join-Path $root "sim\build"
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null

$sources = @(
    (Join-Path $root "src\slot_game.cpp"),
    (Join-Path $root "src\slot_renderer.cpp"),
    (Join-Path $root "sim\test_slot_game.cpp")
) -join " "

$cmd = "call `"$vcvars`" >nul && cd /d `"$buildDir`" && cl /nologo /EHsc /std:c++17 /O2 /D_CRT_SECURE_NO_WARNINGS $sources /Fe:test_slot_game.exe && test_slot_game.exe"
& $env:ComSpec /c $cmd
if ($LASTEXITCODE -ne 0) { throw "test_slot_game failed (exit $LASTEXITCODE)" }
