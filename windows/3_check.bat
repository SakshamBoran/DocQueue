@echo off
title DocQueue check
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0check.ps1"
