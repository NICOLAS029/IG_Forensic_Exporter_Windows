@echo off
title IG Forensic Exporter
cd /d "%~dp0"
py ig_forensic_exporter.py
if errorlevel 1 (
  python ig_forensic_exporter.py
)
if errorlevel 1 (
  echo.
  echo La aplicacion no pudo iniciar.
  echo Ejecuta primero INSTALAR.bat.
  pause
)
