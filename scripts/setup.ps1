# One-time setup: checks prerequisites, creates the Python virtual environment,
# installs backend and frontend dependencies and creates the env files.
# Usage (from the project root):  .\scripts\setup.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Write-Host "== Checking prerequisites ==" -ForegroundColor Cyan

& "$PSScriptRoot\check-ffmpeg.ps1"
if ($LASTEXITCODE -ne 0) { exit 1 }

if (Get-Command py -ErrorAction SilentlyContinue) {
    $python = @("py", "-3")
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $python = @("python")
} else {
    Write-Host "[missing] Python. Install it:  winget install --id Python.Python.3.12 -e" -ForegroundColor Red
    exit 1
}
$pyExe = $python[0]
$pyArgs = @()
if ($python.Count -gt 1) { $pyArgs = $python[1..($python.Count - 1)] }
Write-Host "[ok]      $(& $pyExe @pyArgs --version)" -ForegroundColor Green

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    Write-Host "[missing] Node.js. Install it:  winget install --id OpenJS.NodeJS.LTS -e" -ForegroundColor Red
    exit 1
}
Write-Host "[ok]      Node $(node --version)" -ForegroundColor Green

Write-Host ""
Write-Host "== Backend ==" -ForegroundColor Cyan
Set-Location "$root\backend"
if (-not (Test-Path ".venv")) {
    & $pyExe @pyArgs -m venv .venv
}
& ".\.venv\Scripts\python.exe" -m pip install --upgrade pip
& ".\.venv\Scripts\python.exe" -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { Write-Host "pip install failed" -ForegroundColor Red; exit 1 }
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created backend\.env (add an LLM API key there)" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "== Frontend ==" -ForegroundColor Cyan
Set-Location "$root\frontend"
npm install
if ($LASTEXITCODE -ne 0) { Write-Host "npm install failed" -ForegroundColor Red; exit 1 }
if (-not (Test-Path ".env.local")) {
    Copy-Item ".env.local.example" ".env.local"
}

Set-Location $root
Write-Host ""
Write-Host "Setup complete. Start both servers with:  .\scripts\dev.ps1" -ForegroundColor Green
