# Starts the backend (http://127.0.0.1:8000) and the frontend
# (http://localhost:3000), each in its own PowerShell window.
# Usage (from the project root):  .\scripts\dev.ps1

$root = Split-Path -Parent $PSScriptRoot

if (-not (Test-Path "$root\backend\.venv\Scripts\python.exe")) {
    Write-Host "Run .\scripts\setup.ps1 first." -ForegroundColor Red
    exit 1
}

Start-Process powershell -ArgumentList @(
    "-NoExit", "-Command",
    "Set-Location '$root\backend'; .\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000"
)

Start-Process powershell -ArgumentList @(
    "-NoExit", "-Command",
    "Set-Location '$root\frontend'; npm run dev"
)

Write-Host "Backend:  http://127.0.0.1:8000/api/health"
Write-Host "Frontend: http://localhost:3000"
