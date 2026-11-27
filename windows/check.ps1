# Quick health check for DocQueue on Windows. Writes check_log.txt in the project folder.
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$env:TESSDATA_PREFIX = Join-Path $root "tessdata"
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User") + ";C:\Program Files\Tesseract-OCR"
$py = Join-Path $root ".venv\Scripts\python.exe"
$out = Join-Path $root "check_log.txt"
& {
    "== python";    & $py --version 2>&1
    "== tesseract"; tesseract --version 2>&1 | Select-Object -First 1; tesseract --list-langs 2>&1
    "== aws";       aws --version 2>&1
    "== sam";       sam --version 2>&1
    "== docker";    docker --version 2>&1; docker info --format "engine {{.ServerVersion}}" 2>&1 | Select-Object -First 3
    "== wsl";       wsl --status 2>&1 | Select-Object -First 6
    "== aws identity"; aws sts get-caller-identity --output json 2>&1
    "== ocr";       & $py scripts\ocr_check.py 2>&1
    "== DONE"
} *>&1 | Out-File -FilePath $out -Encoding utf8
