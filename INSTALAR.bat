@echo off
title Instalar IG Forensic Exporter
cd /d "%~dp0"
echo.
echo === IG Forensic Exporter ===
echo Instalando/actualizando dependencias...
echo.
py -m pip install --upgrade pip
if errorlevel 1 (
  echo.
  echo No se encontro el comando "py". Intentando con "python"...
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt
) else (
  py -m pip install -r requirements.txt
)
echo.
echo Instalacion terminada.
pause
