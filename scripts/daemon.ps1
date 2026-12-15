# Manage the auto-chest daemon and its logon task. ASCII-only file.
#   -Action register   (re)point the logon task at THIS folder, then start the daemon through it
#   -Action start      start the daemon (through the task if it is registered and points here)
#   -Action stop       stop the task instance and any daemon started from this folder
#   -Action restart    stop, then start
#   -Action remove     stop, then delete the task
# Tappo itself is never touched here. Paths come from the script location: the task stores
# absolute paths, so it must be registered again after the project folder is moved or renamed.
param(
    [ValidateSet('register', 'start', 'stop', 'restart', 'remove')]
    [string]$Action = 'start',
    [string]$TaskName = 'WuwaTappoAutoChest',
    [string]$PythonW = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

function Test-TaskPointsHere($task) {
    # The task's action runs THIS folder's tappo_autochest.py (not a stale path from before
    # the folder was moved, or another copy of the project).
    foreach ($a in $task.Actions) {
        if ($a.Arguments -and $a.Arguments.IndexOf($script:DaemonScript, [StringComparison]::OrdinalIgnoreCase) -ge 0) { return $true }
    }
    return $false
}

function Start-DaemonDirect {
    # No (usable) task: start pythonw right here.
    if (-not $PythonW) { $PythonW = Find-PythonW }
    # Strip env poison inherited from Git Bash etc. (PYTHONUTF8 / PYTHONIOENCODING change how
    # subprocess output is decoded); the daemon is written to be independent of them.
    Remove-Item Env:PYTHONUTF8 -ErrorAction SilentlyContinue
    Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue
    Start-Process -FilePath $PythonW -ArgumentList ('"' + $script:DaemonScript + '"') -WorkingDirectory $script:ProjectRoot
    Write-Host ('Daemon started directly via ' + $PythonW)
}

function Start-DaemonViaTask {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host 'Daemon started through the logon task.'
}

function Register-Full {
    # Full account name (DOMAIN\user or COMPUTER\user): survives $env:USERNAME quirks on
    # Microsoft/AzureAD-style accounts where the bare name does not identify the logon session.
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name)
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 2)
    # Runs as the current user at normal privilege (no admin needed), only while that user is logged on.
    Register-ScheduledTask -TaskName $TaskName -Action $taskAction -Trigger $trigger -Settings $settings -Force | Out-Null
}

switch ($Action) {
    'stop' {
        Stop-Daemon -TaskName $TaskName
    }
    'start' {
        if (@(Get-DaemonProcess).Count -gt 0) {
            Write-Host 'Daemon is already running.'
            break
        }
        $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($task -and (Test-TaskPointsHere $task)) { Start-DaemonViaTask } else { Start-DaemonDirect }
    }
    'restart' {
        Stop-Daemon -TaskName $TaskName
        $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($task -and (Test-TaskPointsHere $task)) { Start-DaemonViaTask } else { Start-DaemonDirect }
    }
    'register' {
        if (-not (Test-Path $script:DaemonScript)) { throw ('tappo_autochest.py not found in: ' + $script:ProjectRoot) }
        if (-not $PythonW) { $PythonW = Find-PythonW }
        if (-not (Test-Path $PythonW)) { throw ('pythonw.exe not found: ' + $PythonW) }
        # Named taskAction on purpose: PowerShell variable names are case-insensitive, so a local
        # variable called action would overwrite this script's own -Action parameter.
        $taskAction = New-ScheduledTaskAction -Execute $PythonW -Argument ('"' + $script:DaemonScript + '"') -WorkingDirectory $script:ProjectRoot

        $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($existing) {
            # Keep trigger/settings/principal of the existing task, only repoint the action.
            try {
                Set-ScheduledTask -TaskName $TaskName -Action $taskAction | Out-Null
                Write-Host 'Autostart task updated to the current folder.'
            } catch {
                Write-Host ('Set-ScheduledTask failed (' + $_.Exception.Message + '), re-creating the task.')
                Register-Full
                Write-Host 'Autostart task re-created (runs at logon).'
            }
        } else {
            Register-Full
            Write-Host 'Autostart task created (runs at logon).'
        }
        # One daemon only: whatever is running now was started outside the task or by an older
        # registration, so stop it before the task starts a fresh instance.
        Stop-Daemon -TaskName $TaskName
        Start-DaemonViaTask
        Write-Host ('Daemon started from: ' + $script:DaemonScript)
    }
    'remove' {
        Stop-Daemon -TaskName $TaskName
        $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($task) {
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
            Write-Host 'Autostart task removed.'
        } else {
            Write-Host 'Autostart task was not installed.'
        }
    }
}
