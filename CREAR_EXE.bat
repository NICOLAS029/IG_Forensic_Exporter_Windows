@echo off
title Crear EXE - IG Forensic Exporter
cd /d "%~dp0"
echo.
echo === Generador de EXE ===
echo Esto instalara PyInstaller y creara un ejecutable local para Windows.
echo.
py -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
  python -m pip install -r requirements.txt pyinstaller
  python -m PyInstaller --noconfirm --clean --onefile --windowed --name "IG_Forensic_Exporter" ig_forensic_exporter.py
) else (
  py -m PyInstaller --noconfirm --clean --onefile --windowed --name "IG_Forensic_Exporter" ig_forensic_exporter.py
)
echo.
echo Si termino correctamente, el EXE esta en la carpeta:
echo dist\IG_Forensic_Exporter.exe
pause
