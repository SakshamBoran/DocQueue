# DocQueue setup for Windows.
# Installs Tesseract OCR, AWS CLI, AWS SAM CLI and Docker Desktop with winget,
# creates a Python virtual environment with the project's libraries, and checks
# that everything works. Safe to run more than once: installed tools are skipped.
# Output is also written to setup_log.txt in the project folder.

$ErrorActionPreference = "Continue"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
Start-Transcript -Path (Join-Path $root "setup_log.txt") -Force | Out-Null

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
}
function Has($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Section($text) { Write-Host ""; Write-Host "==== $text ====" }

$tessDir = "C:\Program Files\Tesseract-OCR"

Section "System"
Write-Host ([Environment]::OSVersion.VersionString)
if (-not (Has "winget")) {
    Write-Host "WINGET MISSING: install 'App Installer' from the Microsoft Store, then run this again."
    Stop-Transcript | Out-Null
    exit 1
}
Write-Host "winget $(winget --version)"

# ---------------------------------------------------------------- tools
$packages = @(
    @{ Id = "UB-Mannheim.TesseractOCR"; Cmd = "tesseract" },
    @{ Id = "Amazon.AWSCLI";            Cmd = "aws" },
    @{ Id = "Amazon.SAM-CLI";           Cmd = "sam" },
    @{ Id = "Docker.DockerDesktop";     Cmd = "docker" }
)
foreach ($p in $packages) {
    Refresh-Path
    if (Test-Path "$tessDir\tesseract.exe") { $env:Path += ";$tessDir" }
    if (Has $p.Cmd) { Section "$($p.Id): already installed"; continue }
    Section "Installing $($p.Id) (approve the Windows admin prompt if one appears)"
    winget install --id $p.Id -e --source winget --accept-package-agreements --accept-source-agreements --silent
    Write-Host "winget exit code: $LASTEXITCODE"
}

# Put Tesseract on the user PATH so new terminals find it.
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ((Test-Path "$tessDir\tesseract.exe") -and ($userPath -notlike "*Tesseract-OCR*")) {
    [Environment]::SetEnvironmentVariable("Path", ($userPath.TrimEnd(";") + ";$tessDir"), "User")
    Write-Host "Added $tessDir to your user PATH"
}
Refresh-Path
if (Test-Path "$tessDir\tesseract.exe") { $env:Path += ";$tessDir" }

# ---------------------------------------------------------------- Python
Section "Python"
$python = $null
foreach ($candidate in @("py -3.12", "py -3.11", "python")) {
    $exe, $arg = $candidate.Split(" ", 2)
    if (Has $exe) {
        $ver = & $exe $arg -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($ver -and [version]$ver -ge [version]"3.10") { $python = $candidate; break }
    }
}
if (-not $python) {
    Section "Installing Python 3.12"
    winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements --silent
    Refresh-Path
    $python = "py -3.12"
}
Write-Host "Using: $python"
$exe, $arg = $python.Split(" ", 2)
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $exe $arg -m venv .venv
}
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
& $venvPy -m pip install --upgrade pip --quiet
& $venvPy -m pip install --quiet pillow pytesseract boto3 "botocore[crt]" "moto[s3,dynamodb,sns,sqs]>=5" pytest matplotlib
Write-Host "pip exit code: $LASTEXITCODE"

# ---------------------------------------------------------------- checks
$env:TESSDATA_PREFIX = Join-Path $root "tessdata"
Section "Versions"
& $venvPy --version
if (Has "tesseract") { tesseract --version 2>&1 | Select-Object -First 1; Write-Host "languages:"; tesseract --list-langs 2>&1 } else { Write-Host "tesseract NOT FOUND" }
if (Has "aws") { aws --version } else { Write-Host "aws NOT FOUND (open a new terminal or restart)" }
if (Has "sam") { sam --version } else { Write-Host "sam NOT FOUND (open a new terminal or restart)" }
if (Has "docker") { docker --version } else { Write-Host "docker NOT FOUND (restart Windows after installing Docker Desktop)" }

Section "Unit tests"
& $venvPy -m pytest tests -q 2>&1 | Select-Object -Last 3

Section "Real OCR check"
& $venvPy -c "import sys; sys.path.insert(0, 'worker'); from ocr import run_ocr; from analyze import analyze; r = run_ocr('sample_docs/exam_circular_003.png', 'eng'); a = analyze(r['text']); print('confidence', r['confidence'], r['quality']); print('type', a['docType'], 'dates', [(d['date'], d['kind']) for d in a['dates']]); h = run_ocr('sample_docs/hindi_notice_1_007.png', 'eng+hin'); print('hindi confidence', h['confidence'], 'dates', [d['date'] for d in analyze(h['text'])['dates']])"

Section "Docker"
if (Has "docker") {
    docker info --format "Docker engine running: {{.ServerVersion}}" 2>&1 | Select-Object -First 1
}

Section "SETUP FINISHED"
Stop-Transcript | Out-Null
