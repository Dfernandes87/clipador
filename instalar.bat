@echo off
title Clipador - instalacao
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar.ps1"
echo.
echo  (o registro completo ficou em install-log.txt)
pause
