<#
  Step 3 setup - create a Python virtual environment for the fixer agent.

  Usage (from D:\Grocery store):
    powershell -ExecutionPolicy Bypass -File scripts\step3-setup.ps1

  Creates .venv, installs the store's test dependencies (the agent runs the store's
  tests), runs the agent's own tests, then runs the setup check.
  The agent itself needs no extra packages (standard library only).
#>
$ErrorActionPreference = "Continue"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Fail($message) {
    Write-Host "ERROR: $message" -ForegroundColor Red
    exit 1
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail "Git is not installed (winget install -e --id Git.Git), then open a new PowerShell window." }

# Prefer Python 3.12 (what CI uses); the pinned packages may not have wheels for very new versions.
$python = $null
foreach ($v in @("3.12", "3.13", "3.11", "3.10")) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py "-$v" --version *> $null
        if ($LASTEXITCODE -eq 0) { $python = @("py", "-$v"); break }
    }
}
if (-not $python -and (Get-Command python -ErrorAction SilentlyContinue)) { $python = @("python") }
if (-not $python) { Fail "Python not found. Install it:  winget install -e --id Python.Python.3.12   then open a new PowerShell window." }

$exe = $python[0]
$extra = @($python | Select-Object -Skip 1)
Write-Host ("Using: " + (& $exe @extra --version)) -ForegroundColor Cyan

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $exe @extra -m venv .venv
    if ($LASTEXITCODE -ne 0) { Fail "Could not create the virtual environment." }
}
$venvPython = ".venv\Scripts\python.exe"

& $venvPython -m pip install --upgrade pip --quiet
& $venvPython -m pip install -r store\requirements.txt --quiet
if ($LASTEXITCODE -ne 0) {
    Fail "Package install failed. If you are on a very new Python, install 3.12 (winget install -e --id Python.Python.3.12), delete the .venv folder and run this again."
}
Write-Host "Dependencies installed." -ForegroundColor Green

Write-Host "`nRunning the store tests ..." -ForegroundColor Cyan
Push-Location store
& ..\$venvPython -m pytest -q
$storeOk = $LASTEXITCODE
Pop-Location
if ($storeOk -ne 0) { Fail "Store tests failed." }

Write-Host "`nRunning the agent's own tests ..." -ForegroundColor Cyan
& $venvPython -m pytest agent\tests -q
if ($LASTEXITCODE -ne 0) { Fail "Agent tests failed." }

Write-Host "`nSetup check:" -ForegroundColor Cyan
& $venvPython -m agent check --ping
Write-Host "`nNext:  .venv\Scripts\python -m agent run --issue 2 --dry-run" -ForegroundColor Green
