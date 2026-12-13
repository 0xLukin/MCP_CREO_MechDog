<#
.SYNOPSIS
    One-command MSVC + Creo 12.4 Pro/TOOLKIT builder for build\creo_worker.exe.
.DESCRIPTION
    Zero-argument turnkey build script used by developers, CI, and recover_service.
    Runs compiler preflight, compiles changed C++ translation units with /W3 /we4552,
    links build\creo_worker.exe (plus callback DLLs if changed), updates build\source.sha256
    and build\constants.json, and verifies that creo_worker.exe build-info matches source.sha256.
    Never launches Creo Parametric.
#>
[CmdletBinding()]
param(
    [switch]$Force,
    [switch]$ShowLog
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BuildDir = Join-Path $RepoRoot "build"
$WorkerExe = Join-Path $BuildDir "creo_worker.exe"
$StampFile = Join-Path $BuildDir "source.sha256"
$BuildLog = Join-Path $BuildDir "build.log"

# 1. Locate Python interpreter (.venv preferred)
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPython) {
    $PythonExe = $VenvPython
} else {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) {
        Write-Error "Python interpreter not found (.venv\Scripts\python.exe or PATH python)."
        exit 1
    }
    $PythonExe = $cmd.Source
}

# 2. Ensure generated feature-type header exists
$FeatTypesInc = Join-Path $RepoRoot "native\feat_types_generated.inc"
$GenFeatScript = Join-Path $RepoRoot "tools\gen_feat_types.py"
if ((-not (Test-Path $FeatTypesInc)) -and (Test-Path $GenFeatScript)) {
    Write-Host "[build_worker] Generating native\feat_types_generated.inc..."
    & $PythonExe $GenFeatScript
    if ($LASTEXITCODE -ne 0) {
        Write-Error "gen_feat_types.py failed with exit code $LASTEXITCODE"
        exit $LASTEXITCODE
    }
}

# 3. Optional forced rebuild
if ($Force) {
    Write-Host "[build_worker] -Force specified: invalidating build cache markers..."
    if (Test-Path $StampFile) { Remove-Item -Force $StampFile }
    $ObjDir = Join-Path $BuildDir "obj"
    if (Test-Path $ObjDir) {
        Get-ChildItem -Path $ObjDir -Filter "*.json" -ErrorAction SilentlyContinue | Remove-Item -Force
    }
    $PchStamp = Join-Path $BuildDir "pch_build.json"
    if (Test-Path $PchStamp) { Remove-Item -Force $PchStamp }
}

# 4. Invoke unified native build pipeline (computes exact source.sha256, runs preflight, compiles & links)
Write-Host "[build_worker] Building creo_worker.exe from $RepoRoot ..."
$env:PYTHONPATH = Join-Path $RepoRoot "src"
$BuildPy = @'
import sys, traceback
from pathlib import Path
from creo_mechdog import bridge
from creo_mechdog.bridge_parts import native_build

# Auto-include Phase 2/3 v2_*.cpp translation units (e.g. v2_skeleton.cpp, v2_drawing.cpp)
# without mutating src/creo_mechdog/bridge_parts/native_build.py.
native_dir = Path(bridge.ROOT) / 'native'
base_tus = list(bridge.NATIVE_TUS)
existing = set(base_tus)
extra_v2 = sorted(
    p.name for p in native_dir.glob('v2_*.cpp') if p.name not in existing
)
if extra_v2:
    insert_at = base_tus.index('worker.cpp') if 'worker.cpp' in base_tus else len(base_tus)
    for idx, tu in enumerate(extra_v2):
        base_tus.insert(insert_at + idx, tu)
    updated_tus = tuple(base_tus)
    bridge.NATIVE_TUS = updated_tus
    native_build.NATIVE_TUS = updated_tus
    print('AUTO_INCLUDED_TUS=' + ','.join(extra_v2))

try:
    exe = bridge.build_native()
    print('BUILT_EXE=' + str(exe))
except Exception:
    traceback.print_exc()
    sys.exit(2)
'@

$prevLogTime = $null
if (Test-Path $BuildLog) {
    $prevLogTime = (Get-Item $BuildLog).LastWriteTimeUtc
}

& $PythonExe -c $BuildPy
$buildExit = $LASTEXITCODE
if ($buildExit -ne 0) {
    Write-Host "[build_worker] BUILD FAILED (exit=$buildExit). Tail of build\build.log:" -ForegroundColor Red
    if (Test-Path $BuildLog) {
        Get-Content $BuildLog -Tail 120 | ForEach-Object { Write-Host $_ }
    }
    exit $buildExit
}

# 5. Inspect compiler warnings in build.log if a compilation ran
$logUpdated = $false
if (Test-Path $BuildLog) {
    $newLogTime = (Get-Item $BuildLog).LastWriteTimeUtc
    if (($null -eq $prevLogTime) -or ($newLogTime -ne $prevLogTime)) {
        $logUpdated = $true
    }
}
if ($logUpdated) {
    $logLines = Get-Content $BuildLog -ErrorAction SilentlyContinue
    $warnings = @($logLines | Where-Object { $_ -match ":\s*warning\s+[A-Z0-9]+:" })
    $errors = @($logLines | Where-Object { $_ -match ":\s*(fatal\s+)?error\s+[A-Z0-9]+:" })
    Write-Host ("[build_worker] Compiler log summary: {0} errors, {1} warnings." -f $errors.Count, $warnings.Count)
    if ($warnings.Count -gt 0) {
        $warnings | ForEach-Object { Write-Host "  $_" -ForegroundColor Yellow }
    }
    if ($ShowLog) {
        $logLines | ForEach-Object { Write-Host $_ }
    }
} else {
    Write-Host "[build_worker] Up-to-date cache hit (no recompilation required)."
}

# 6. Verify built binary exists and embedded digest matches build\source.sha256 (offline, zero Creo launch)
if (-not (Test-Path $WorkerExe)) {
    Write-Error "Expected binary not found: $WorkerExe"
    exit 3
}
if (-not (Test-Path $StampFile)) {
    Write-Error "Expected source digest stamp not found: $StampFile"
    exit 3
}

# Prepend Creo runtime DLL directories to process PATH so creo_worker.exe build-info resolves Creo DLLs cleanly
$CreoRoot = $null
if ($env:MECHDOG_CREO_ROOT) { $CreoRoot = $env:MECHDOG_CREO_ROOT }
elseif ($env:CREO_ROOT) { $CreoRoot = $env:CREO_ROOT }
else {
    $CfgFile = Join-Path $RepoRoot "config.json"
    if (Test-Path $CfgFile) {
        try {
            $cfgObj = Get-Content $CfgFile -Raw | ConvertFrom-Json
            if ($cfgObj.creo_root) { $CreoRoot = [string]$cfgObj.creo_root }
        } catch {}
    }
}
if ($CreoRoot) {
    $CommonDir = Join-Path $CreoRoot "Common Files"
    $DllDirs = @(
        (Join-Path $CommonDir "x86e_win64\lib"),
        (Join-Path $CommonDir "x86e_win64\obj"),
        (Join-Path $CommonDir "libs\dfor\lib")
    ) | Where-Object { Test-Path $_ }
    if ($DllDirs.Count -gt 0) {
        $env:PATH = (($DllDirs -join ";") + ";" + $env:PATH)
    }
}

$expectedDigest = (Get-Content $StampFile -Raw).Trim()
$buildInfoRaw = & $WorkerExe build-info
if ($LASTEXITCODE -ne 0) {
    Write-Error "creo_worker.exe build-info failed with exit code $LASTEXITCODE"
    exit 4
}

try {
    $buildInfo = $buildInfoRaw | ConvertFrom-Json
} catch {
    Write-Error "creo_worker.exe build-info returned invalid JSON: $buildInfoRaw"
    exit 4
}

$embeddedDigest = $null
if ($null -ne $buildInfo.source_digest) {
    $embeddedDigest = [string]$buildInfo.source_digest
} elseif ($null -ne $buildInfo.source_sha256) {
    $embeddedDigest = [string]$buildInfo.source_sha256
} elseif ($null -ne $buildInfo.build_source_digest) {
    $embeddedDigest = [string]$buildInfo.build_source_digest
}

if ([string]::IsNullOrWhiteSpace($embeddedDigest)) {
    Write-Error "creo_worker.exe build-info did not report a source digest field: $buildInfoRaw"
    exit 5
}

if ($embeddedDigest.Trim().ToLowerInvariant() -ne $expectedDigest.ToLowerInvariant()) {
    Write-Error "Source digest mismatch! build\source.sha256=$expectedDigest vs binary=$embeddedDigest"
    exit 5
}

Write-Host "[build_worker] SUCCESS: $WorkerExe" -ForegroundColor Green
Write-Host "[build_worker] Verified source_digest == build\source.sha256 == $expectedDigest" -ForegroundColor Green
exit 0
