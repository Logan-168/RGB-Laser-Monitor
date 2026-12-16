@echo off
chcp 65001 >nul
cd /d "%~dp0"
python combined_monitor.py --source image2spectrum --mock --no-save --simulate
if errorlevel 1 pause
