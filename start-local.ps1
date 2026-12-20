# Local start (when Docker image pull fails). ASCII-only.
[CmdletBinding()]
param(
  [string]$PythonExe = "",
  [string]$CondaEnv = "doc-parse"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Resolve-Python {
  if ($PythonExe -and (Test-Path $PythonExe)) { return $PythonExe }
  $candidates = @(
    (Join-Path $env:USERPROFILE ".conda\envs\$CondaEnv\python.exe"),
    "C:\Users\C\.conda\envs\$CondaEnv\python.exe"
  )
  foreach ($c in $candidates) {
    if (Test-Path $c) { return $c }
  }
  return "python"
}

$py = Resolve-Python
# Avoid broken/mixed packages from %APPDATA%\Python\Python3x\site-packages
$env:PYTHONNOUSERSITE = "1"
Write-Host "Python: $py"
Write-Host "Root:   $Root"

try {
  $r = Invoke-WebRequest -Uri "http://127.0.0.1:8300/health" -UseBasicParsing -TimeoutSec 2
  if ($r.StatusCode -ge 200 -and $r.StatusCode -lt 300) {
    Write-Host "[skip] doc_parser already healthy on :8300"
    exit 0
  }
} catch { }

Start-Process powershell -ArgumentList @(
  "-NoExit", "-Command",
  "`$env:PYTHONNOUSERSITE='1'; Set-Location '$Root'; & '$py' -m uvicorn api.main:app --host 127.0.0.1 --port 8300"
)
Start-Process powershell -ArgumentList @(
  "-NoExit", "-Command",
  "`$env:PYTHONNOUSERSITE='1'; Set-Location '$Root'; & '$py' -m worker.parse"
)
Write-Host "Started api :8300 and worker.parse windows."
