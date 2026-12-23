@echo off
title Clipador
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo  Rode primeiro o instalar.bat
  pause
  exit /b
)
if exist "ffmpeg-dir.txt" set /p FFDIR=<"ffmpeg-dir.txt"
if defined FFDIR set "PATH=%FFDIR%;%PATH%"
set "PATH=%~dp0.venv\Scripts;%PATH%"
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check --upgrade yt-dlp streamlink pillow >nul 2>nul
".venv\Scripts\python.exe" -m lance
if exist "data\reiniciando.flag" (
  del "data\reiniciando.flag"
  exit
)
pause
