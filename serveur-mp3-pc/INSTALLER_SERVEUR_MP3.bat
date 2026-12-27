@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Installation du serveur MP3 Ma musique...
py -m pip install --upgrade pip
py -m pip install -r requirements-mp3.txt
if errorlevel 1 (
  echo.
  echo Installation impossible. Verifie que Python est installe.
  pause
  exit /b 1
)
echo.
echo Installation terminee.
pause
