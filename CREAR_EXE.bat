@echo off
title Crear EXE - IG Forensic Exporter
cd /d "%~dp0"
echo.
echo === Generador de EXE ===
echo Esto instalara PyInstaller y creara un ejecutable local para Windows.
echo Playwright requiere que Chromium este instalado en la maquina donde se ejecute.
echo.

py -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
  echo.
  echo No se encontro el comando "py" o fallo pip. Intentando con "python"...
  python -m pip install -r requirements.txt pyinstaller
  if errorlevel 1 goto :error
  python -m playwright install chromium
  if errorlevel 1 goto :error
  python -m PyInstaller --noconfirm --clean --onefile --windowed --collect-all playwright --name "IG_Forensic_Exporter" ig_forensic_exporter.py
  if errorlevel 1 goto :error
) else (
  py -m playwright install chromium
  if errorlevel 1 goto :error
  py -m PyInstaller --noconfirm --clean --onefile --windowed --collect-all playwright --name "IG_Forensic_Exporter" ig_forensic_exporter.py
  if errorlevel 1 goto :error
)

echo.
echo Si termino correctamente, el EXE esta en la carpeta:
echo dist\IG_Forensic_Exporter.exe
echo.
echo En otro equipo, instala primero Chromium con:
echo python -m playwright install chromium
pause
exit /b 0

:error
echo.
echo No fue posible crear el EXE. Revisa el mensaje anterior.
pause
exit /b 1
