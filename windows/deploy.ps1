# Deploys DocQueue to AWS with SAM, then publishes the website.
# Everything is also written to deploy_log.txt in the project folder.

$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$log = Join-Path $root "deploy_log.txt"
Set-Content -Path $log -Value "" -Encoding UTF8
function Log($text) { Write-Host $text; Add-Content -Path $log -Value $text -Encoding UTF8 }
function Run([scriptblock]$cmd) {
    & $cmd 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; Add-Content -Path $log -Value $line -Encoding UTF8 }
    return $LASTEXITCODE
}
function Stop-With($message) { Log ""; Log "STOPPED: $message"; Log "==== DEPLOY END ===="; exit 1 }

$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")

Log "==== 1. AWS sign-in ===="
if ((Run { aws sts get-caller-identity --output json }) -ne 0) {
    Stop-With "AWS CLI is not signed in. Run 'aws login' (or 'aws configure') in a terminal, then run 4_deploy.bat again."
}
$region = (aws configure get region) 2>$null
Log "CLI default region: $region (the deploy itself uses ap-southeast-2 from samconfig.toml)"

Log "==== 2. Docker ===="
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    $exe = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    if (Test-Path $exe) { Log "Starting Docker Desktop..."; Start-Process $exe }
    for ($i = 0; $i -lt 36; $i++) {
        Start-Sleep -Seconds 5
        docker info *> $null
        if ($LASTEXITCODE -eq 0) { break }
    }
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Stop-With "Docker engine is not running. Open Docker Desktop, accept its agreement, wait until it says 'Engine running', then run 4_deploy.bat again."
}
Log "Docker engine is running."

Log "==== 3. Python 3.12 for SAM ===="
$py312 = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312"
if (-not (Test-Path "$py312\python.exe")) {
    Log "Installing Python 3.12 (just for packaging the Lambda functions)..."
    Run { winget install --id Python.Python.3.12 -e --scope user --source winget --accept-package-agreements --accept-source-agreements --silent } | Out-Null
}
if (-not (Test-Path "$py312\python.exe")) { Stop-With "Python 3.12 could not be installed." }
$env:Path = "$py312;$py312\Scripts;" + $env:Path
Run { python --version } | Out-Null

Log "==== 4. sam build ===="
if ((Run { sam build }) -ne 0) { Stop-With "sam build failed (see above)." }

Log "==== 5. sam deploy ===="
$code = Run { sam deploy --no-progressbar }
if ($code -ne 0) { Stop-With "sam deploy failed (see above)." }

Log "==== 6. Publish website ===="
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
Run { & $venvPy -m pip install --quiet "botocore[crt]" } | Out-Null
if ((Run { & $venvPy scripts\publish_frontend.py }) -ne 0) { Stop-With "Publishing the website failed (see above)." }

Log "==== DEPLOY SUCCEEDED ===="
Log "==== DEPLOY END ===="
