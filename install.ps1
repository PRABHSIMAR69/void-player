$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ZipUrl = "https://github.com/PRABHSIMAR69/void-player/archive/refs/heads/main.zip"

function Add-ToUserPath([string]$Dir) {
    if (-not $Dir -or -not (Test-Path $Dir)) { return }
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $userPath) { $userPath = "" }
    $parts = $userPath -split ";" | Where-Object { $_ -ne "" }
    if ($parts -notcontains $Dir) {
        [Environment]::SetEnvironmentVariable("Path", (($parts + $Dir) -join ";"), "User")
    }
    $sessParts = $env:Path -split ";" | Where-Object { $_ -ne "" }
    if ($sessParts -notcontains $Dir) {
        $env:Path = "$Dir;$env:Path"
    }
}

function Test-RealPython([string]$Exe, [string[]]$PrefixArgs) {
    if (-not (Get-Command $Exe -ErrorAction SilentlyContinue)) { return $false }
    try {
        $out = & $Exe @PrefixArgs -c "import sys; print(1 if sys.version_info >= (3,11) else 0)" 2>$null
        return ($LASTEXITCODE -eq 0 -and ($out -join "").Trim() -eq "1")
    } catch { return $false }
}

Write-Host "Installing void-player..." -ForegroundColor Magenta

if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv tool install --force "void-player @ $ZipUrl"
    & uv tool update-shell 2>$null
    Add-ToUserPath (Join-Path $env:USERPROFILE ".local\bin")
} elseif (Test-RealPython "py" @("-3")) {
    & py -3 -m pip install --upgrade --no-warn-script-location $ZipUrl
    $scriptDir = & py -3 -c "import os, sys, sysconfig; cands=[sysconfig.get_path('scripts', 'nt_user'), sysconfig.get_path('scripts'), os.path.join(sys.prefix, 'Scripts')]; print(next((p for p in cands if p and os.path.exists(os.path.join(p, 'void-player.exe'))), ''))"
    if ($scriptDir) { Add-ToUserPath $scriptDir.Trim() }
} elseif (Test-RealPython "python" @()) {
    & python -m pip install --upgrade --no-warn-script-location $ZipUrl
    $scriptDir = & python -c "import os, sys, sysconfig; cands=[sysconfig.get_path('scripts', 'nt_user'), sysconfig.get_path('scripts'), os.path.join(sys.prefix, 'Scripts')]; print(next((p for p in cands if p and os.path.exists(os.path.join(p, 'void-player.exe'))), ''))"
    if ($scriptDir) { Add-ToUserPath $scriptDir.Trim() }
} else {
    Write-Host "Python 3.11+ not found. Installing uv runtime..." -ForegroundColor Yellow
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    Add-ToUserPath (Join-Path $env:USERPROFILE ".local\bin")
    Add-ToUserPath (Join-Path $env:USERPROFILE ".cargo\bin")
    & uv tool install --force --python 3.12 "void-player @ $ZipUrl"
    & uv tool update-shell 2>$null
}

Write-Host ""
if (Get-Command void-player -ErrorAction SilentlyContinue) {
    $ver = & void-player --version
    Write-Host "$ver is ready!" -ForegroundColor Green
    Write-Host "  void-widget   -> 60 FPS floating desktop widget + synced lyrics" -ForegroundColor Cyan
    Write-Host "  void-live     -> Terminal Live Sync (Spotify / Feishin / browser)" -ForegroundColor Cyan
    Write-Host "  void-player   -> Local lossless FLAC / MP3 / WAV player" -ForegroundColor Cyan
} else {
    Write-Host "Installed! Reopen your terminal, or run:  python -m void_player --live" -ForegroundColor Yellow
}
