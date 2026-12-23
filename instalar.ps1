# Instalador do Clipador (chamado pelo instalar.bat). Grava tudo em install-log.txt.
$ErrorActionPreference = 'Continue'
Set-Location -LiteralPath $PSScriptRoot
try { Start-Transcript -Path (Join-Path $PSScriptRoot 'install-log.txt') -Force | Out-Null } catch {}

function Say($m) { Write-Host "`n  $m" -ForegroundColor Cyan }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User') + ';' +
                (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links')
}
function Has-Winget { [bool](Get-Command winget -ErrorAction SilentlyContinue) }

function Test-Py([string[]]$cmd) {
    try {
        $exe = $cmd[0]; $rest = @(); if ($cmd.Count -gt 1) { $rest = $cmd[1..($cmd.Count - 1)] }
        $out = & $exe @rest -c "import sys; v=sys.version_info; print('OK' if (3,10)<=v[:2]<=(3,13) else 'VER', sys.version.split()[0])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out -match '^OK') { Write-Host "  Python encontrado: $($cmd -join ' ') -> $out"; return $true }
        if ($out) { Write-Host "  Ignorando $($cmd -join ' ') ($out): o Clipador precisa do Python 3.10 a 3.13" }
    } catch {}
    return $false
}

function Find-Python {
    $cands = @(
        @('py', '-3.12'), @('py', '-3.11'), @('py', '-3.13'), @('py', '-3.10'),
        @((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe')),
        @((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe')),
        @((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe')),
        @('C:\Program Files\Python312\python.exe'), @('C:\Program Files\Python311\python.exe'),
        @('C:\Program Files\Python313\python.exe'), @('python')
    )
    foreach ($c in $cands) {
        if ($c[0] -like '*\*' -and -not (Test-Path -LiteralPath $c[0])) { continue }
        if ($c[0] -notlike '*\*' -and -not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
        # o "python" da Microsoft Store (WindowsApps) é só um atalho vazio
        if ($c[0] -eq 'python') {
            $src = (Get-Command python).Source
            if ($src -like '*WindowsApps*') { Write-Host "  Ignorando o atalho da Microsoft Store ($src)"; continue }
        }
        if (Test-Py $c) { return , $c }
    }
    return $null
}

Write-Host "`n  === Instalando o Clipador ===" -ForegroundColor White
Write-Host "  Pasta: $PSScriptRoot"
Write-Host "  Windows: $([Environment]::OSVersion.VersionString)"

# 1. Python ---------------------------------------------------------------
Say "1/4  Python"
$py = Find-Python
if (-not $py) {
    if (Has-Winget) {
        Write-Host "  Instalando o Python 3.12 (pode levar alguns minutos)..."
        winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements --silent
        Refresh-Path
        $py = Find-Python
    } else {
        Write-Host "  O winget não está disponível neste Windows."
    }
}
if (-not $py) {
    Write-Host "`n  ERRO: não consegui encontrar nem instalar o Python 3.12." -ForegroundColor Red
    Write-Host "  Instale manualmente em https://www.python.org/downloads/release/python-3128/"
    Write-Host "  (marque 'Add python.exe to PATH') e rode o instalar.bat de novo."
    Write-Host "STATUS: FALHOU_PYTHON"; try { Stop-Transcript | Out-Null } catch {}; exit 1
}

# 2. FFmpeg ---------------------------------------------------------------
Say "2/4  FFmpeg"
function Find-FFmpeg {
    $c = Get-Command ffmpeg -ErrorAction SilentlyContinue
    if ($c) { return (Split-Path $c.Source) }
    $pk = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (Test-Path $pk) {
        $f = Get-ChildItem $pk -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($f) { return $f.DirectoryName }
    }
    return $null
}
$ff = Find-FFmpeg
if (-not $ff -and (Has-Winget)) {
    Write-Host "  Instalando o FFmpeg..."
    winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements --silent
    Refresh-Path
    $ff = Find-FFmpeg
}
if (-not $ff) {
    Write-Host "`n  ERRO: FFmpeg não encontrado." -ForegroundColor Red
    Write-Host "STATUS: FALHOU_FFMPEG"; try { Stop-Transcript | Out-Null } catch {}; exit 1
}
Write-Host "  FFmpeg em: $ff"
Set-Content -LiteralPath (Join-Path $PSScriptRoot 'ffmpeg-dir.txt') -Value $ff -Encoding ascii
$env:Path = "$ff;$env:Path"

# 3. Ambiente Python e bibliotecas ------------------------------------------
Say "3/4  Bibliotecas (a parte mais demorada)"
$venvPy = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPy)) {
    $exe = $py[0]; $rest = @(); if ($py.Count -gt 1) { $rest = $py[1..($py.Count - 1)] }
    & $exe @rest -m venv (Join-Path $PSScriptRoot '.venv')
}
if (-not (Test-Path $venvPy)) {
    Write-Host "`n  ERRO: não consegui criar o ambiente .venv" -ForegroundColor Red
    Write-Host "STATUS: FALHOU_VENV"; try { Stop-Transcript | Out-Null } catch {}; exit 1
}
& $venvPy -m pip install --upgrade pip --disable-pip-version-check
& $venvPy -m pip install -r (Join-Path $PSScriptRoot 'requirements.txt') --disable-pip-version-check
if ($LASTEXITCODE -ne 0) {
    Write-Host "`n  ERRO instalando as bibliotecas." -ForegroundColor Red
    Write-Host "STATUS: FALHOU_PIP"; try { Stop-Transcript | Out-Null } catch {}; exit 1
}

# 4. Placa NVIDIA (opcional) -----------------------------------------------
Say "4/4  Aceleração por placa de vídeo"
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    & $venvPy -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*" --disable-pip-version-check
    Write-Host "  NVIDIA configurada"
} else { Write-Host "  Sem placa NVIDIA: transcrição vai pelo processador" }

& $venvPy -c "import fastapi, cv2, faster_whisper, streamlink, yt_dlp, chat_downloader; print('  Bibliotecas: OK')"
if ($LASTEXITCODE -ne 0) {
    Write-Host "`n  ERRO: alguma biblioteca não abriu. Rode o instalar.bat de novo; se repetir, mande o install-log.txt." -ForegroundColor Red
    Write-Host "STATUS: FALHOU_TESTE"; try { Stop-Transcript | Out-Null } catch {}; exit 1
}
Write-Host "`n  PRONTO! Agora é só abrir o abrir-clipador.bat`n" -ForegroundColor Green
Write-Host "STATUS: OK"
try { Stop-Transcript | Out-Null } catch {}
