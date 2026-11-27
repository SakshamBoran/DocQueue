# Publishes (or re-publishes) the DocQueue website to S3 after a deploy.
# Output is also written to publish_log.txt in the project folder.
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$log = Join-Path $root "publish_log.txt"
Set-Content -Path $log -Value "" -Encoding UTF8
function Run([scriptblock]$cmd) {
    & $cmd 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; Add-Content -Path $log -Value $line -Encoding UTF8 }
    return $LASTEXITCODE
}
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
Add-Content -Path $log -Value "==== Installing botocore[crt] (needed for 'aws login' credentials) ====" -Encoding UTF8
Run { & $venvPy -m pip install --quiet "botocore[crt]" } | Out-Null
Add-Content -Path $log -Value "==== Publishing website ====" -Encoding UTF8
$code = Run { & $venvPy scripts\publish_frontend.py }
if ($code -eq 0) { Add-Content -Path $log -Value "==== PUBLISH SUCCEEDED ====" -Encoding UTF8 }
else { Add-Content -Path $log -Value "==== PUBLISH FAILED ====" -Encoding UTF8 }
