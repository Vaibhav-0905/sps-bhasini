[CmdletBinding()]
param(
    [int]$FailureThreshold = 3,
    [int]$CooldownMinutes = 15
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Write-Log {
    param(
        [string]$Message,
        [string]$Level = "INFO"
    )

    $line = "{0} [{1}] {2}" -f (Get-Date).ToString("o"), $Level.ToUpperInvariant(), $Message
    Write-Host $line
    Add-Content -LiteralPath $script:LogPath -Value $line
}

function Load-DotEnvIntValue {
    param(
        [string]$Path,
        [string]$Name,
        [int]$DefaultValue
    )

    if (-not (Test-Path -LiteralPath $Path)) {
        return $DefaultValue
    }

    foreach ($line in Get-Content -LiteralPath $Path) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
        $pair = $trimmed.Split('=', 2)
        if ($pair.Count -ne 2) { continue }
        if ($pair[0].Trim() -ne $Name) { continue }

        $parsed = 0
        if ([int]::TryParse($pair[1].Trim(), [ref]$parsed) -and $parsed -gt 0) {
            return $parsed
        }
    }

    return $DefaultValue
}

function ConvertTo-HashtableObject {
    param($InputObject)

    if ($null -eq $InputObject) {
        return $null
    }

    if ($InputObject -is [System.Collections.IDictionary]) {
        $result = @{}
        foreach ($key in $InputObject.Keys) {
            $result[[string]$key] = ConvertTo-HashtableObject -InputObject $InputObject[$key]
        }
        return $result
    }

    if ($InputObject -is [System.Management.Automation.PSCustomObject]) {
        $result = @{}
        foreach ($property in $InputObject.PSObject.Properties) {
            $result[$property.Name] = ConvertTo-HashtableObject -InputObject $property.Value
        }
        return $result
    }

    if (($InputObject -is [System.Collections.IEnumerable]) -and -not ($InputObject -is [string])) {
        $items = New-Object System.Collections.ArrayList
        foreach ($item in $InputObject) {
            [void]$items.Add((ConvertTo-HashtableObject -InputObject $item))
        }
        return ,([object[]]$items.ToArray())
    }

    return $InputObject
}

function ConvertFrom-JsonCompat {
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Json)

    if ([string]::IsNullOrWhiteSpace($Json)) {
        return $null
    }

    $parsed = $Json | ConvertFrom-Json
    if ($null -eq $parsed) {
        return $null
    }

    return ConvertTo-HashtableObject -InputObject $parsed
}

function Load-State {
    if (-not (Test-Path -LiteralPath $script:WatchdogStatePath)) {
        return @{
            consecutiveFailures = 0
        }
    }

    try {
        $raw = Get-Content -LiteralPath $script:WatchdogStatePath -Raw
        $state = ConvertFrom-JsonCompat -Json $raw
        if ($null -eq $state) {
            return @{
                consecutiveFailures = 0
            }
        }
        if (-not ($state -is [System.Collections.IDictionary])) {
            throw "Watchdog state must be a JSON object."
        }
        if (-not $state.ContainsKey("consecutiveFailures")) {
            $state["consecutiveFailures"] = 0
        }
        return $state
    } catch {
        Write-Log "Failed to parse watchdog state; resetting it. Error: $($_.Exception.Message)" "WARN"
        return @{
            consecutiveFailures = 0
        }
    }
}

function Save-State {
    param([hashtable]$State)

    $State["updatedAt"] = (Get-Date).ToString("o")
    $State | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $script:WatchdogStatePath -Encoding utf8
}

function Get-ActiveCallIds {
    if (-not (Test-Path -LiteralPath $script:CallStatusPath)) {
        return @()
    }

    try {
        $raw = Get-Content -LiteralPath $script:CallStatusPath -Raw
        $payload = ConvertFrom-JsonCompat -Json $raw
        if (-not ($payload -is [System.Collections.IDictionary])) {
            return @()
        }

        $now = Get-Date
        $activeCallIds = New-Object System.Collections.ArrayList
        foreach ($callSid in $payload.Keys) {
            $entry = $payload[$callSid]
            if (-not ($entry -is [System.Collections.IDictionary])) {
                continue
            }

            $status = [string]($entry["status"])
            if ([string]::IsNullOrWhiteSpace($status)) {
                continue
            }
            if ($script:TerminalCallStatuses -contains $status.ToLowerInvariant()) {
                continue
            }

            $updatedAtRaw = [string]($entry["updatedAt"])
            if ($updatedAtRaw) {
                try {
                    $updatedAt = [datetime]::Parse($updatedAtRaw)
                    if (($now - $updatedAt).TotalMinutes -gt $script:ActiveCallMaxAgeMinutes) {
                        continue
                    }
                } catch {
                }
            }

            [void]$activeCallIds.Add([string]$callSid)
        }

        return ,([string[]]$activeCallIds.ToArray())
    } catch {
        Write-Log "Failed to inspect active call state; proceeding without call restart guard. Error: $($_.Exception.Message)" "WARN"
        return @()
    }
}

function Restart-ServiceFast {
    Write-Log "Triggering fast UAT restart via deploy-uat.ps1" "WARN"
    & powershell.exe -ExecutionPolicy Bypass -File $script:DeployScript -FastRestart -SkipAutoRestartTask
    return $LASTEXITCODE
}

$ServiceRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$RuntimeRoot = Split-Path -Parent $ServiceRoot
$EnvPath = Join-Path $ServiceRoot ".env"
$RunDir = Join-Path $ServiceRoot "run"
$LogsDir = Join-Path $ServiceRoot "logs"
$VenvPython = Join-Path $ServiceRoot ".venv\Scripts\python.exe"
$ProbeScript = Join-Path $ServiceRoot "watchdog_probe.py"
$DeployScript = Join-Path $ServiceRoot "deploy-uat.ps1"
$WatchdogStatePath = Join-Path $RunDir "watchdog-state.json"
$LogPath = Join-Path $LogsDir "watchdog-uat.log"
$CallStatusPath = Join-Path $ServiceRoot "data\_call_status.json"
$TerminalCallStatuses = @("completed", "failed", "canceled", "busy", "no-answer")
$ActiveCallMaxAgeMinutes = 240

New-Item -ItemType Directory -Force -Path $RunDir | Out-Null
New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null

$port = Load-DotEnvIntValue -Path $EnvPath -Name "PORT" -DefaultValue 3002
$healthUrl = "http://127.0.0.1:$port/health"
$state = Load-State

if (-not (Test-Path -LiteralPath $VenvPython) -or -not (Test-Path -LiteralPath $ProbeScript)) {
    Write-Log "Watchdog dependencies missing; attempting fast restart bootstrap." "WARN"
    $restartExit = Restart-ServiceFast
    $state["lastRestartAt"] = (Get-Date).ToString("o")
    $state["lastRestartExitCode"] = $restartExit
    $state["consecutiveFailures"] = if ($restartExit -eq 0) { 0 } else { [int]$state["consecutiveFailures"] + 1 }
    Save-State -State $state
    exit $restartExit
}

$probeLines = @(& $VenvPython $ProbeScript --service-root $ServiceRoot --health-url $healthUrl 2>&1)
$probeExitCode = $LASTEXITCODE
$probePayload = if ($probeLines.Count -gt 0) { $probeLines[-1] } else { "" }
$probeResult = $null

try {
    if ($probePayload) {
        $probeResult = ConvertFrom-JsonCompat -Json $probePayload
    }
} catch {
    Write-Log "Failed to parse watchdog probe output. Error: $($_.Exception.Message) Payload: $probePayload" "ERROR"
}

if ($probeExitCode -eq 0 -and $probeResult -and $probeResult["ok"]) {
    $state["consecutiveFailures"] = 0
    $state["lastSuccessAt"] = (Get-Date).ToString("o")
    $state["lastFailureSummary"] = $null
    Save-State -State $state
    Write-Log "Watchdog health check passed for $healthUrl in $($probeResult["elapsed_s"])s"
    exit 0
}

$state["consecutiveFailures"] = [int]$state["consecutiveFailures"] + 1
$state["lastFailureAt"] = (Get-Date).ToString("o")
$failureSummary = if ($probeResult) {
    ($probeResult["failed_checks"] -join ", ")
} elseif ($probePayload) {
    $probePayload
} else {
    "probe failed without output"
}
$state["lastFailureSummary"] = $failureSummary
Write-Log "Watchdog health check failed (count=$($state["consecutiveFailures"])) summary=$failureSummary" "WARN"

$now = Get-Date
$cooldownActive = $false
if ($state.ContainsKey("lastRestartAt") -and $state["lastRestartAt"]) {
    try {
        $lastRestartAt = [datetime]::Parse($state["lastRestartAt"])
        if (($now - $lastRestartAt).TotalMinutes -lt $CooldownMinutes) {
            $cooldownActive = $true
        }
    } catch {
    }
}

if ([int]$state["consecutiveFailures"] -ge $FailureThreshold -and -not $cooldownActive) {
    $activeCallIds = Get-ActiveCallIds
    if ($activeCallIds.Count -gt 0) {
        $state["restartDeferredAt"] = $now.ToString("o")
        $state["restartDeferredReason"] = "active_call"
        Write-Log "Restart threshold reached but active calls are still running; deferring restart. active_calls=$($activeCallIds -join ',')" "WARN"
        Save-State -State $state
        exit 1
    }

    $restartExit = Restart-ServiceFast
    $state["lastRestartAt"] = $now.ToString("o")
    $state["lastRestartExitCode"] = $restartExit
    if ($restartExit -eq 0) {
        $state["consecutiveFailures"] = 0
        $state["lastRecoveryAt"] = (Get-Date).ToString("o")
        Write-Log "Watchdog restart completed successfully." "WARN"
    } else {
        Write-Log "Watchdog restart failed with exit code $restartExit." "ERROR"
    }
} elseif ([int]$state["consecutiveFailures"] -ge $FailureThreshold -and $cooldownActive) {
    Write-Log "Restart threshold reached but cooldown is still active; skipping restart." "WARN"
}

Save-State -State $state
exit 1
