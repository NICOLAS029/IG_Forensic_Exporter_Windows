@echo off
title Instalar IG Forensic Exporter
cd /d "%~dp0"
echo.
echo === IG Forensic Exporter ===
echo Instalando/actualizando dependencias Python...
echo.

py -m pip install --upgrade pip
if errorlevel 1 (
  echo.
  echo No se encontro el comando "py". Intentando con "python"...
  python -m pip install --upgrade pip
  if errorlevel 1 goto :error
  python -m pip install -r requirements.txt
  if errorlevel 1 goto :error
  echo.
  echo Instalando Chromium de Playwright...
  python -m playwright install chromium
  if errorlevel 1 goto :error
) else (
  py -m pip install -r requirements.txt
  if errorlevel 1 goto :error
  echo.
  echo Instalando Chromium de Playwright...
  py -m playwright install chromium
  if errorlevel 1 goto :error
)

echo.
echo Instalacion terminada.
pause
exit /b 0

:error
echo.
echo La instalacion fallo. Revisa el mensaje anterior.
pause
exit /b 1
