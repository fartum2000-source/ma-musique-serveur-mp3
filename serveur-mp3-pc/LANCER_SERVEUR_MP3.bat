@echo off
chcp 65001 >nul
cd /d "%~dp0"
py server_mp3.py
if errorlevel 1 (
  echo.
  echo S'il manque quelque chose, lance d'abord INSTALLER_SERVEUR_MP3.bat.
  pause
)
