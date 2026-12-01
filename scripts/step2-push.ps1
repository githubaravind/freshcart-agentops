<#
  Step 2a - put the project on GitHub.

  Usage (from D:\Grocery store):
    powershell -ExecutionPolicy Bypass -File scripts\step2-push.ps1 -RepoUrl https://github.com/YOUR-USERNAME/freshcart-agentops.git

  What it does:
    1. moves setup\github -> .github (CI workflow + issue template)
    2. git init on branch main, sets your git name/email if missing
    3. refuses to continue if .env would be committed
    4. commits everything and pushes to your GitHub repo
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$RepoUrl
)

$ErrorActionPreference = "Continue"
Set-Location (Split-Path $PSScriptRoot -Parent)
Write-Host "Project folder: $(Get-Location)" -ForegroundColor Cyan

function Fail($message) {
    Write-Host "ERROR: $message" -ForegroundColor Red
    exit 1
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Fail "Git is not installed. Run:  winget install -e --id Git.Git   then open a NEW PowerShell window and try again."
}

# 1. CI workflow into place
if (Test-Path "setup\github") {
    if (Test-Path ".github") { Fail ".github already exists. Move the files from setup\github into it by hand." }
    Move-Item "setup\github" ".github"
    if (-not (Get-ChildItem "setup" -Force)) { Remove-Item "setup" }
    Write-Host "Moved setup\github -> .github" -ForegroundColor Green
}

# 2. Repository + identity
if (-not (Test-Path ".git")) {
    git init -b main | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail "git init failed." }
    Write-Host "Created git repository (branch main)" -ForegroundColor Green
}
if (-not (git config user.name)) {
    $name = Read-Host "Your name for git commits"
    git config user.name "$name"
}
if (-not (git config user.email)) {
    $email = Read-Host "Your email for git commits (use your GitHub email)"
    git config user.email "$email"
}

# 3. Stage and make sure no secrets go in
git add -A
$staged = git diff --cached --name-only
if ($staged -match '(^|/)\.env$') {
    git reset -q -- .env
    Fail ".env was about to be committed. Check that .gitignore contains the line .env"
}

git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
    git commit -q -m "Step 1: FreshCart store with OpenTelemetry, Prometheus, Loki, Tempo and Grafana"
    if ($LASTEXITCODE -ne 0) { Fail "git commit failed." }
    Write-Host "Committed $(@($staged).Count) files" -ForegroundColor Green
} else {
    Write-Host "Nothing new to commit" -ForegroundColor Yellow
}

# 4. Remote + push
git remote get-url origin 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { git remote set-url origin $RepoUrl } else { git remote add origin $RepoUrl }

Write-Host "Pushing to $RepoUrl ... (a GitHub sign-in window may open the first time)" -ForegroundColor Cyan
git push -u origin main
if ($LASTEXITCODE -ne 0) {
    Fail "Push failed. Check the repo URL, that the repo exists and is empty, and that you signed in to GitHub."
}

$web = $RepoUrl -replace '\.git$', ''
Write-Host ""
Write-Host "Done. Watch the CI run here (should turn green in ~2 minutes):" -ForegroundColor Green
Write-Host "  $web/actions"
