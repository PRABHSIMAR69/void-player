$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ZipUrl = "https://github.com/PRABHSIMAR69/void-player/archive/refs/heads/main.zip"

function Add-ToUserPath([string]$Dir) {
    if (-not $Dir -or -not (Test-Path $Dir)) { return }
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $userPath) { $userPath = "" }
    $parts = $userPath -split ";" | Where-Object { $_ -ne "" }
    if ($parts -notcontains $Dir) {
        $newUserPath = ($parts + $Dir) -join ";"
        [Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
    }
    $sessParts = $env:Path -split ";" | Where-Object { $_ -ne "" }
    if ($sessParts -notcontains $Dir) {
        $env:Path = "$Dir;$env:Path"
    }
}

Write-Host "Installing void-player..." -ForegroundColor Magenta

if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv tool install --force "void-player @ $ZipUrl"
    & uv tool update-shell 2>$null
    Add-ToUserPath (Join-Path $env:USERPROFILE ".local\bin")
} else {
    $pyCmd = $null
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $pyCmd = "python"
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        $pyCmd = "py"
    }

    if ($pyCmd) {
        if ($pyCmd -eq "py") {
            & py -3 -m pip install --upgrade --no-warn-script-location $ZipUrl
            $scriptDir = & py -3 -c "import os, sysconfig; ps=[sysconfig.get_path('scripts', 'nt_user'), sysconfig.get_path('scripts')]; print(next((p for p in ps if p and os.path.exists(os.path.join(p, 'void-player.exe'))), ''))"
        } else {
            & python -m pip install --upgrade --no-warn-script-location $ZipUrl
            $scriptDir = & python -c "import os, sysconfig; ps=[sysconfig.get_path('scripts', 'nt_user'), sysconfig.get_path('scripts')]; print(next((p for p in ps if p and os.path.exists(os.path.join(p, 'void-player.exe'))), ''))"
        }
        if ($scriptDir) {
            Add-ToUserPath $scriptDir.Trim()
        }
    } else {
        Write-Host "Python not found. Installing uv runtime..." -ForegroundColor Yellow
        Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
        Add-ToUserPath (Join-Path $env:USERPROFILE ".local\bin")
        & uv tool install --force --python 3.12 "void-player @ $ZipUrl"
        & uv tool update-shell 2>$null
    }
}

Write-Host "" 
Write-Host "void-player installed!" -ForegroundColor Green
Write-Host "Run:  void live       (Spotify / Windows Live Sync)" -ForegroundColor Cyan
Write-Host "Run:  void-player     (Local FLAC / MP3 / WAV player)" -ForegroundColor Cyan
