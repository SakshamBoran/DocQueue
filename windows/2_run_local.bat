@echo off
title DocQueue local server
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_local.ps1"
pause
