[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ServiceRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonPath = Join-Path $ServiceRoot ".venv\Scripts\python.exe"
$ScriptPath = Join-Path $ServiceRoot "diagnose_sarvam.py"

if (-not (Test-Path -LiteralPath $PythonPath)) {
    throw "Missing Python virtualenv at $PythonPath. Run deploy-uat.ps1 first."
}

if (-not (Test-Path -LiteralPath $ScriptPath)) {
    throw "Missing diagnostic script at $ScriptPath."
}

Push-Location $ServiceRoot
try {
    & $PythonPath $ScriptPath
    if ($LASTEXITCODE -ne 0) {
        throw "Sarvam diagnostic failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}
