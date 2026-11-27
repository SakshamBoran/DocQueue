@echo off
title DocQueue setup
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_windows.ps1"
echo.
echo Setup window can be closed now.
pause
