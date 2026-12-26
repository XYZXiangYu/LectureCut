@echo off
if not exist "%~dp0.venv\Scripts\pythonw.exe" goto setup
if not exist "%~dp0.venv\Lib\site-packages\PySide6\QtWidgets.pyd" goto setup
if not exist "%~dp0.venv\Lib\site-packages\mpv.py" goto setup
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0player.py" %*
exit /b
:setup
echo Run setup_player.ps1 in this folder to install the desktop player.
pause
