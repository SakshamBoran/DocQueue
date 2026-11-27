# Runs DocQueue on this laptop (no AWS): http://localhost:8000
# Server output is also written to run_local_log.txt in the project folder.
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$env:TESSDATA_PREFIX = Join-Path $root "tessdata"
$env:Path += ";C:\Program Files\Tesseract-OCR"
$env:PYTHONUNBUFFERED = "1"
$log = Join-Path $root "run_local_log.txt"
Write-Host "Starting DocQueue at http://localhost:8000  (close this window to stop it)"
& (Join-Path $root ".venv\Scripts\python.exe") scripts\local_server.py *>&1 | Tee-Object -FilePath $log
