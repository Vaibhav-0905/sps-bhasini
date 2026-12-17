[CmdletBinding()]
param(
    [switch]$RemoveStartupTask
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ServiceRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidPath = Join-Path $ServiceRoot "run\uvicorn.pid"
$StatePath = Join-Path $ServiceRoot "run\service-state.json"
$EnvPath = Join-Path $ServiceRoot ".env"
$port = 3002

if (Test-Path -LiteralPath $EnvPath) {
    foreach ($line in Get-Content -LiteralPath $EnvPath) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
        $pair = $trimmed.Split('=', 2)
        if ($pair.Count -eq 2 -and $pair[0].Trim() -eq "PORT") {
            $parsed = 0
            if ([int]::TryParse($pair[1].Trim(), [ref]$parsed) -and $parsed -gt 0) {
                $port = $parsed
            }
        }
    }
}

$stopped = $false

if (Test-Path -LiteralPath $StatePath) {
    try {
        $state = Get-Content -LiteralPath $StatePath -Raw | ConvertFrom-Json
        $trackedIds = @()
        if ($state.launcherPid) { $trackedIds += [int]$state.launcherPid }
        if ($state.listenerPids) { $trackedIds += @($state.listenerPids | ForEach-Object { [int]$_ }) }
        foreach ($trackedId in ($trackedIds | Select-Object -Unique)) {
            $process = Get-Process -Id $trackedId -ErrorAction SilentlyContinue
            if ($process) {
                Stop-Process -Id $trackedId -Force
                Write-Host "Stopped tracked PID $trackedId from service-state.json."
                $stopped = $true
            }
        }
        Remove-Item -LiteralPath $StatePath -Force -ErrorAction SilentlyContinue
    } catch {
        Write-Warning "Failed to process service-state.json: $($_.Exception.Message)"
    }
}

if (Test-Path -LiteralPath $PidPath) {
    try {
        $storedProcessId = [int](Get-Content -LiteralPath $PidPath | Select-Object -First 1)
        $process = Get-Process -Id $storedProcessId -ErrorAction SilentlyContinue
        if ($process) {
            Stop-Process -Id $storedProcessId -Force
            Write-Host "Stopped PID $storedProcessId from pid file."
            $stopped = $true
        }
        Remove-Item -LiteralPath $PidPath -Force -ErrorAction SilentlyContinue
    } catch {
        Write-Warning "Failed to stop process from pid file: $($_.Exception.Message)"
    }
}

$listeners = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($listeners) {
    foreach ($listener in ($listeners | Select-Object -ExpandProperty OwningProcess -Unique)) {
        try {
            Stop-Process -Id $listener -Force
            Write-Host "Stopped process on port $port with PID $listener."
            $stopped = $true
        } catch {
            Write-Warning "Failed to stop PID ${listener} on port ${port}: $($_.Exception.Message)"
        }
    }
}

if (-not $stopped) {
    Write-Host "No running UAT service process found."
}

if ($RemoveStartupTask) {
    try {
        Unregister-ScheduledTask -TaskName "FeatVoiceAgent-UAT" -Confirm:$false -ErrorAction Stop
        Write-Host "Removed startup task FeatVoiceAgent-UAT."
    } catch {
        Write-Warning "Failed to remove startup task FeatVoiceAgent-UAT: $($_.Exception.Message)"
    }

    try {
        Unregister-ScheduledTask -TaskName "FeatVoiceAgent-UAT-Watchdog" -Confirm:$false -ErrorAction Stop
        Write-Host "Removed watchdog task FeatVoiceAgent-UAT-Watchdog."
    } catch {
        Write-Warning "Failed to remove watchdog task FeatVoiceAgent-UAT-Watchdog: $($_.Exception.Message)"
    }
}
