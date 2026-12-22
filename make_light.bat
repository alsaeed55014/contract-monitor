@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Creating light copy (light_program.zip) ===
python make_light.py --clean
echo.
echo Done. The zip contains only the program files needed to run.
pause
