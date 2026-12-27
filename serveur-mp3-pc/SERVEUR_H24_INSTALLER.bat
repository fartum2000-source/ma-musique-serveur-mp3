@echo off
chcp 65001 >nul
if not exist "%~dp0serveur_h24.ps1" (
  echo Extrais d'abord tout le dossier du zip : clic droit, Extraire tout.
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0serveur_h24.ps1" installer
echo.
pause
