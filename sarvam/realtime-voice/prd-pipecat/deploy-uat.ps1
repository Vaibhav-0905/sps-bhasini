[CmdletBinding()]
param(
    [switch]$SkipPipInstall,
    [switch]$SkipCompileCheck,
    [switch]$SkipAutoRestartTask,
    [switch]$FastRestart,
    [int]$StartupTimeoutSeconds = 60
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Load-DotEnv {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Missing .env file at $Path. Create it first and add the required values."
    }

    $values = @{}
    foreach ($line in Get-Content -LiteralPath $Path) {
        $trimmed = $line.Trim()
        if (-not $trimmed) { continue }
        if ($trimmed.StartsWith('#')) { continue }

        $normalized = $trimmed
        if ($normalized.StartsWith('export ')) {
            $normalized = $normalized.Substring(7).Trim()
        }

        $pair = $normalized.Split('=', 2)
        if ($pair.Count -ne 2) { continue }

        $key = $pair[0].Trim()
        $value = $pair[1].Trim()
        if ($value.Length -ge 2) {
            if (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'"))) {
                $value = $value.Substring(1, $value.Length - 2)
            }
        }

        $values[$key] = $value
    }

    return $values
}

function Require-DotEnvValue {
    param(
        [hashtable]$EnvMap,
        [string[]]$Names,
        [string]$Label
    )

    foreach ($name in $Names) {
        if ($EnvMap.ContainsKey($name) -and $EnvMap[$name]) {
            return $EnvMap[$name]
        }
    }

    throw "Missing required .env value for $Label. Expected one of: $($Names -join ', ')"
}

function Resolve-PythonLauncher {
    $launchers = @(
        @{ Command = "py"; Arguments = @("-3.12") },
        @{ Command = "py"; Arguments = @("-3") },
        @{ Command = "python"; Arguments = @() }
    )

    foreach ($candidate in $launchers) {
        try {
            $null = & $candidate.Command @($candidate.Arguments + @("--version")) 2>$null
            if ($LASTEXITCODE -eq 0) {
                return $candidate
            }
        } catch {
        }
    }

    throw "Python was not found. Install Python 3.12+ or ensure py/python is on PATH."
}

function Test-IsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Invoke-Python {
    param(
        [hashtable]$Launcher,
        [string[]]$Arguments
    )

    & $Launcher.Command @($Launcher.Arguments + $Arguments)
    if ($LASTEXITCODE -ne 0) {
        throw "Python command failed: $($Launcher.Command) $($Launcher.Arguments + $Arguments -join ' ')"
    }
}

function Stop-ProcessUsingPort {
    param([int]$Port)

    $listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if (-not $listeners) {
        Write-Host "No existing listener found on port $Port."
        return
    }

    $pids = $listeners | Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($processId in $pids) {
        try {
            $process = Get-Process -Id $processId -ErrorAction Stop
            Write-Host "Stopping process $($process.ProcessName) (PID $processId) on port $Port..."
            Stop-Process -Id $processId -Force -ErrorAction Stop
        } catch {
            Write-Warning "Failed to stop PID ${processId} on port ${Port}: $($_.Exception.Message)"
        }
    }
}

function Stop-StaleLiveKitWorkers {
    param([string]$CurrentServiceRoot)

    $normalizedCurrentRoot = $CurrentServiceRoot.ToLowerInvariant()
    $workers = Get-CimInstance Win32_Process |
        Where-Object {
            $commandLine = ($_.CommandLine -as [string])
            if (-not $commandLine) { return $false }

            $normalized = $commandLine.ToLowerInvariant()
            return (
                $normalized -match 'livekit_agent\.py' -and
                $normalized -match '\sstart(\s|$)' -and
                (
                    $normalized.Contains($normalizedCurrentRoot) -or
                    ($normalized.Contains('sps-bhasini') -and $normalized.Contains('sarvam\realtime-voice\prd-pipecat'))
                )
            )
        }

    if (-not $workers) {
        Write-Host "No stale PRD Pipecat LiveKit worker processes found."
        return
    }

    foreach ($worker in $workers) {
        try {
            Write-Host "Stopping stale LiveKit worker PID $($worker.ProcessId): $($worker.CommandLine)"
            Stop-Process -Id $worker.ProcessId -Force -ErrorAction Stop
        } catch {
            Write-Warning "Failed to stop stale LiveKit worker PID $($worker.ProcessId): $($_.Exception.Message)"
        }
    }
}

function Wait-ForHealth {
    param(
        [string]$Url,
        [int]$TimeoutSeconds
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 10
            if ($response.StatusCode -eq 200) {
                return $true
            }
        } catch {
        }
        Start-Sleep -Seconds 2
    }

    return $false
}

function Register-AutostartTask {
    param(
        [string]$ScriptPath,
        [int]$StartupTimeoutSeconds
    )

    $taskName = "FeatVoiceAgent-UAT"
    $actionArgs = @(
        "-ExecutionPolicy", "Bypass",
        "-File", "`"$ScriptPath`"",
        "-SkipPipInstall",
        "-StartupTimeoutSeconds", "$StartupTimeoutSeconds"
    )

    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument ($actionArgs -join " ")
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Hours 2)
    $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest

    Register-ScheduledTask `
        -TaskName $taskName `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -Principal $principal `
        -Force | Out-Null

    return $taskName
}

function Register-WatchdogTask {
    param([string]$ScriptPath)

    $taskName = "FeatVoiceAgent-UAT-Watchdog"
    $actionArgs = @(
        "-ExecutionPolicy", "Bypass",
        "-File", "`"$ScriptPath`""
    )

    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument ($actionArgs -join " ")
    $trigger = New-ScheduledTaskTrigger `
        -Once `
        -At ((Get-Date).AddMinutes(1)) `
        -RepetitionInterval (New-TimeSpan -Minutes 1) `
        -RepetitionDuration (New-TimeSpan -Days 3650)
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
    $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest

    Register-ScheduledTask `
        -TaskName $taskName `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -Principal $principal `
        -Force | Out-Null

    return $taskName
}

$ServiceRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Resolve-Path (Join-Path $ServiceRoot "..")
$EnvPath = Join-Path $ServiceRoot ".env"
$RequirementsPath = Join-Path $ServiceRoot "requirements.txt"
$VenvPath = Join-Path $ServiceRoot ".venv"
$VenvPython = Join-Path $VenvPath "Scripts\python.exe"
$RunDir = Join-Path $ServiceRoot "run"
$LogsDir = Join-Path $ServiceRoot "logs"
$PidPath = Join-Path $RunDir "uvicorn.pid"
$StatePath = Join-Path $RunDir "service-state.json"
$OutLog = Join-Path $LogsDir "uvicorn-uat.out.log"
$ErrLog = Join-Path $LogsDir "uvicorn-uat.err.log"

Write-Step "Loading .env"
$envMap = Load-DotEnv -Path $EnvPath

$null = Require-DotEnvValue -EnvMap $envMap -Names @("SARVAM_API_KEY") -Label "Sarvam API key"
$null = Require-DotEnvValue -EnvMap $envMap -Names @("GOOGLE_API_KEY", "GEMINI_API_KEY") -Label "Google/Gemini API key"
$dialerProvider = "twilio"
if ($envMap.ContainsKey("DIALER_PROVIDER") -and $envMap["DIALER_PROVIDER"]) {
    $dialerProvider = $envMap["DIALER_PROVIDER"].Trim().ToLowerInvariant()
}

if ($dialerProvider -eq "livekit" -or $dialerProvider -eq "a1routes" -or $dialerProvider -eq "a1routes-livekit") {
    $null = Require-DotEnvValue -EnvMap $envMap -Names @("LIVEKIT_URL") -Label "LiveKit URL"
    $null = Require-DotEnvValue -EnvMap $envMap -Names @("LIVEKIT_API_KEY") -Label "LiveKit API key"
    $null = Require-DotEnvValue -EnvMap $envMap -Names @("LIVEKIT_API_SECRET") -Label "LiveKit API secret"
    $null = Require-DotEnvValue -EnvMap $envMap -Names @("LIVEKIT_OUTBOUND_TRUNK_ID") -Label "LiveKit outbound trunk ID"
    $null = Require-DotEnvValue -EnvMap $envMap -Names @("LIVEKIT_FROM_NUMBER") -Label "LiveKit from number"
} else {
    $null = Require-DotEnvValue -EnvMap $envMap -Names @("TWILIO_ACCOUNT_SID") -Label "Twilio account SID"
    $null = Require-DotEnvValue -EnvMap $envMap -Names @("TWILIO_AUTH_TOKEN") -Label "Twilio auth token"
    $null = Require-DotEnvValue -EnvMap $envMap -Names @("SERVER_URL", "PRD_PUBLIC_BASE_URL") -Label "public server URL"
    $null = Require-DotEnvValue -EnvMap $envMap -Names @("TWILIO_FROM_NUMBER", "PRD_TWILIO_FROM_NUMBER") -Label "Twilio from number"
}

$port = 3002
if ($envMap.ContainsKey("PORT") -and $envMap["PORT"]) {
    $parsed = 0
    if ([int]::TryParse($envMap["PORT"], [ref]$parsed) -and $parsed -gt 0) {
        $port = $parsed
    } else {
        throw "PORT in .env must be a valid integer. Current value: $($envMap['PORT'])"
    }
}

$liveKitAgentHttpPort = 8081
if ($envMap.ContainsKey("LIVEKIT_AGENT_HTTP_PORT") -and $envMap["LIVEKIT_AGENT_HTTP_PORT"]) {
    $parsedLiveKitPort = 0
    if ([int]::TryParse($envMap["LIVEKIT_AGENT_HTTP_PORT"], [ref]$parsedLiveKitPort) -and $parsedLiveKitPort -gt 0) {
        $liveKitAgentHttpPort = $parsedLiveKitPort
    } else {
        throw "LIVEKIT_AGENT_HTTP_PORT in .env must be a valid integer. Current value: $($envMap['LIVEKIT_AGENT_HTTP_PORT'])"
    }
}

$liveKitWorkerCount = 1
if ($envMap.ContainsKey("LIVEKIT_WORKER_COUNT") -and $envMap["LIVEKIT_WORKER_COUNT"]) {
    $parsedWorkerCount = 0
    if ([int]::TryParse($envMap["LIVEKIT_WORKER_COUNT"], [ref]$parsedWorkerCount) -and $parsedWorkerCount -gt 0) {
        $liveKitWorkerCount = $parsedWorkerCount
    } else {
        throw "LIVEKIT_WORKER_COUNT in .env must be a valid positive integer. Current value: $($envMap['LIVEKIT_WORKER_COUNT'])"
    }
}

Write-Host "Using service root: $ServiceRoot"
Write-Host "Using port: $port"
if ($dialerProvider -eq "livekit" -or $dialerProvider -eq "a1routes" -or $dialerProvider -eq "a1routes-livekit") {
    Write-Host "Using LiveKit agent HTTP port: $liveKitAgentHttpPort"
    Write-Host "Using LiveKit worker count: $liveKitWorkerCount"
}

if ($FastRestart) {
    $SkipPipInstall = $true
    $SkipCompileCheck = $true
}

if (-not $SkipAutoRestartTask) {
    Write-Step "Registering Windows startup tasks"
    if (-not (Test-IsAdministrator)) {
        throw "Startup-task registration requires an elevated PowerShell session. Re-run this script as Administrator."
    }
    try {
        $taskName = Register-AutostartTask -ScriptPath $MyInvocation.MyCommand.Path -StartupTimeoutSeconds $StartupTimeoutSeconds
        $watchdogTaskName = Register-WatchdogTask -ScriptPath (Join-Path $ServiceRoot "watchdog-uat.ps1")
        Write-Host "Startup task registered: $taskName"
        Write-Host "Watchdog task registered: $watchdogTaskName"
    } catch {
        throw "Failed to register the Windows startup tasks. Run this script in an elevated PowerShell session. Details: $($_.Exception.Message)"
    }
} else {
    Write-Host "Skipping scheduled-task registration because -SkipAutoRestartTask was provided."
}

Write-Step "Resolving Python"
$launcher = Resolve-PythonLauncher
Write-Host "Python launcher: $($launcher.Command) $($launcher.Arguments -join ' ')"

Write-Step "Preparing folders"
New-Item -ItemType Directory -Force -Path $RunDir | Out-Null
New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null

if (-not (Test-Path -LiteralPath $VenvPython)) {
    Write-Step "Creating virtual environment"
    Invoke-Python -Launcher $launcher -Arguments @("-m", "venv", $VenvPath)
}

if (-not $FastRestart) {
    Write-Step "Upgrading pip tooling"
    & $VenvPython -m pip install --upgrade pip setuptools wheel
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to upgrade pip/setuptools/wheel in the virtual environment."
    }
} else {
    Write-Host "Skipping pip tooling upgrade because -FastRestart was provided."
}

if (-not $SkipPipInstall) {
    Write-Step "Installing requirements"
    & $VenvPython -m pip install -r $RequirementsPath
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install Python requirements."
    }
} else {
    Write-Host "Skipping pip install because -SkipPipInstall was provided."
}

if (-not $SkipCompileCheck) {
    Write-Step "Running compile sanity check"
    $compileScript = @"
import pathlib
import py_compile
root = pathlib.Path(r"$ServiceRoot")
for path in sorted(root.glob("*.py")):
    py_compile.compile(str(path), doraise=True)
print("COMPILE_OK")
"@
    $compileScript | & $VenvPython -
    if ($LASTEXITCODE -ne 0) {
        throw "Compile sanity check failed."
    }
} else {
    Write-Host "Skipping compile check because -SkipCompileCheck was provided."
}

Write-Step "Stopping existing process on port $port"
Stop-ProcessUsingPort -Port $port
if ($dialerProvider -eq "livekit" -or $dialerProvider -eq "a1routes" -or $dialerProvider -eq "a1routes-livekit") {
    Write-Step "Stopping stale PRD Pipecat LiveKit workers"
    Stop-StaleLiveKitWorkers -CurrentServiceRoot $ServiceRoot

    Write-Step "Stopping existing LiveKit worker process on port $liveKitAgentHttpPort"
    Stop-ProcessUsingPort -Port $liveKitAgentHttpPort
}

if (Test-Path -LiteralPath $PidPath) {
    Remove-Item -LiteralPath $PidPath -Force -ErrorAction SilentlyContinue
}
if (Test-Path -LiteralPath $StatePath) {
    Remove-Item -LiteralPath $StatePath -Force -ErrorAction SilentlyContinue
}

Write-Step "Starting Uvicorn"
if (Test-Path -LiteralPath $OutLog) { Remove-Item -LiteralPath $OutLog -Force -ErrorAction SilentlyContinue }
if (Test-Path -LiteralPath $ErrLog) { Remove-Item -LiteralPath $ErrLog -Force -ErrorAction SilentlyContinue }

$process = Start-Process `
    -FilePath $VenvPython `
    -ArgumentList @("-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "$port") `
    -WorkingDirectory $ServiceRoot `
    -RedirectStandardOutput $OutLog `
    -RedirectStandardError $ErrLog `
    -PassThru

Set-Content -LiteralPath $PidPath -Value $process.Id -Encoding ascii
Write-Host "Started PID $($process.Id)"

Write-Step "Waiting for health check"
$healthUrl = "http://127.0.0.1:$port/health"
if (-not (Wait-ForHealth -Url $healthUrl -TimeoutSeconds $StartupTimeoutSeconds)) {
    Write-Warning "Health check did not pass within $StartupTimeoutSeconds seconds."
    if (Test-Path -LiteralPath $ErrLog) {
        Write-Host ""
        Write-Host "Last stderr lines:" -ForegroundColor Yellow
        Get-Content -LiteralPath $ErrLog -Tail 80
    }
    throw "Deployment failed because the service did not become healthy."
}

$listenerProcessIds = @()
$listeners = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($listeners) {
    $listenerProcessIds = @($listeners | Select-Object -ExpandProperty OwningProcess -Unique)
}

$listenerPid = if ($listenerProcessIds.Count -gt 0) { [int]$listenerProcessIds[0] } else { [int]$process.Id }
Set-Content -LiteralPath $PidPath -Value $listenerPid -Encoding ascii

$serviceState = @{
    launcherPid = [int]$process.Id
    listenerPids = @($listenerProcessIds | ForEach-Object { [int]$_ })
    port = $port
    healthUrl = $healthUrl
    updatedAt = (Get-Date).ToString("o")
}
$serviceState | ConvertTo-Json | Set-Content -LiteralPath $StatePath -Encoding utf8

Write-Step "Deployment complete"
Write-Host "Health URL: $healthUrl"
Write-Host "PID file: $PidPath"
Write-Host "State file: $StatePath"
Write-Host "stdout log: $OutLog"
Write-Host "stderr log: $ErrLog"
Write-Host "Public base URL from .env: $(Require-DotEnvValue -EnvMap $envMap -Names @('SERVER_URL', 'PRD_PUBLIC_BASE_URL') -Label 'public server URL')"
