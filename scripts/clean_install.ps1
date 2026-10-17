<#
.SYNOPSIS
    Clean installation and automated test runner for MARK LV.

.DESCRIPTION
    Creates a fresh, isolated Python virtual environment, installs pinned
    runtime and development dependencies, and executes the complete test suite.
    DO NOT RUN UNLESS AUTHORIZED BY THE USER.

.PARAMETER VenvPath
    Path where the clean virtual environment will be created. Default: .clean-venv
#>

[CmdletBinding()]
param(
    [string]$VenvPath = ".clean-venv"
)

$ErrorActionPreference = "Stop"

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  MARK LV — Clean Environment Setup and Test Runner       " -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan

# 1. Resolve Python executable
$pythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $pythonExe) {
    $pythonExe = (Get-Command py -ErrorAction SilentlyContinue).Source
}

if (-not $pythonExe) {
    Write-Error "Python executable not found on PATH. Aborting clean install."
    exit 1
}

Write-Host "[1/5] Using base Python: $pythonExe" -ForegroundColor Green

# 2. Create fresh virtual environment
if (Test-Path $VenvPath) {
    Write-Host "[2/5] Removing existing clean venv at $VenvPath..." -ForegroundColor Yellow
    Remove-Item -Recurse -Force $VenvPath
}

Write-Host "[2/5] Creating clean virtual environment at '$VenvPath'..." -ForegroundColor Green
& $pythonExe -m venv $VenvPath

$venvPython = Join-Path $VenvPath "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    # Non-Windows fallback
    $venvPython = Join-Path $VenvPath "bin/python"
}

if (-not (Test-Path $venvPython)) {
    Write-Error "Virtual environment creation failed: $venvPython not found."
    exit 1
}

# 3. Upgrade pip
Write-Host "[3/5] Upgrading pip inside virtual environment..." -ForegroundColor Green
& $venvPython -m pip install --upgrade pip

# 4. Install pinned requirements
Write-Host "[4/5] Installing pinned dependencies from requirements.txt and requirements-dev.txt..." -ForegroundColor Green
& $venvPython -m pip install -r requirements.txt --no-cache-dir
& $venvPython -m pip install -r requirements-dev.txt --no-cache-dir

# 5. Run pytest test suite
Write-Host "[5/5] Executing complete test suite with pytest..." -ForegroundColor Green
& $venvPython -m pytest -v --timeout=60

if ($LASTEXITCODE -eq 0) {
    Write-Host "`n✅ Clean install and all test validations passed successfully!" -ForegroundColor Green
} else {
    Write-Error "`n❌ Test suite failed on clean environment with exit code $LASTEXITCODE."
    exit $LASTEXITCODE
}
