# Verifies that ffmpeg and ffprobe are on PATH and that the build can burn
# subtitles (libass) and encode H.264 (libx264).
# Usage:  .\scripts\check-ffmpeg.ps1

$ok = $true

foreach ($tool in @("ffmpeg", "ffprobe")) {
    $cmd = Get-Command $tool -ErrorAction SilentlyContinue
    if ($cmd) {
        Write-Host "[ok]      $tool -> $($cmd.Source)" -ForegroundColor Green
    } else {
        Write-Host "[missing] $tool is not on PATH" -ForegroundColor Red
        $ok = $false
    }
}

if ($ok) {
    $version = (& ffmpeg -hide_banner -version | Select-Object -First 1)
    Write-Host "          $version"

    $filters = (& ffmpeg -hide_banner -filters) -join "`n"
    if ($filters -match "(?m)^\s*\S+\s+ass\s") {
        Write-Host "[ok]      libass (burned-in captions)" -ForegroundColor Green
    } else {
        Write-Host "[missing] this ffmpeg build has no 'ass' filter (libass)" -ForegroundColor Red
        $ok = $false
    }

    $encoders = (& ffmpeg -hide_banner -encoders) -join "`n"
    if ($encoders -match "libx264") {
        Write-Host "[ok]      libx264 (H.264 encoder)" -ForegroundColor Green
    } else {
        Write-Host "[missing] this ffmpeg build has no libx264 encoder" -ForegroundColor Red
        $ok = $false
    }
}

if (-not $ok) {
    Write-Host ""
    Write-Host "Install a full FFmpeg build, then open a NEW PowerShell window:" -ForegroundColor Yellow
    Write-Host "    winget install --id Gyan.FFmpeg -e"
    exit 1
}

Write-Host ""
Write-Host "FFmpeg is ready." -ForegroundColor Green
exit 0
