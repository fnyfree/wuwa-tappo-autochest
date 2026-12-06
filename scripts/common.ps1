# Shared helpers for the maintenance scripts in this folder. ASCII-only file (PowerShell 5.1
# reads BOM-less .ps1 as ANSI/GBK, and non-ASCII text corrupts the parser).
# Dot-source it:  . (Join-Path $PSScriptRoot 'common.ps1')
#
# This project keeps its footprint on the system to two things, both listed in the README
# section "What it changes on your system":
#   - one value under HKCU\...\AppCompatFlags\Layers  (written/removed by tappo.py install/uninstall)
#   - one scheduled task                              (scripts\daemon.ps1 register/remove)
# Besides those, the scripts only start the processes they manage (daemon, WuwaTappo) and
# stop daemons of this project. Nothing else: no services, drivers, firewall rules,
# machine-wide environment variables, startup entries, or files outside the project folder.

$script:ProjectRoot = Split-Path -Parent $PSScriptRoot
$script:DaemonScript = Join-Path $script:ProjectRoot 'tappo_autochest.py'

function Find-PythonW {
    # 1. pythonw.exe on PATH   2. next to python.exe on PATH   3. wherever the py launcher points.
    # The Microsoft Store alias stubs under WindowsApps are skipped: they only open the Store.
    $pyw = Get-Command pythonw.exe -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike '*\Microsoft\WindowsApps\*' } | Select-Object -First 1
    if ($pyw) { return $pyw.Source }
    $py = Get-Command python.exe -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike '*\Microsoft\WindowsApps\*' } | Select-Object -First 1
    if ($py) {
        $candidate = Join-Path (Split-Path $py.Source) 'pythonw.exe'
        if (Test-Path $candidate) { return $candidate }
    }
    if (Get-Command py.exe -ErrorAction SilentlyContinue) {
        $exe = @(& py -3 -c 'import sys; print(sys.executable)' 2>$null)[0]
        if ($LASTEXITCODE -eq 0 -and $exe) {
            $candidate = Join-Path (Split-Path $exe) 'pythonw.exe'
            if (Test-Path $candidate) { return $candidate }
        }
    }
    throw "Python 3 was not found. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), or pass -PythonW <path to pythonw.exe>."
}

function Get-DaemonProcess {
    # Daemons started from THIS project folder, matched by the full script path: a second copy
    # of the project elsewhere is left alone (its daemon holds the same single-instance lock).
    Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($script:DaemonScript, [StringComparison]::OrdinalIgnoreCase) -ge 0 }
}

function Stop-Daemon {
    # Stop the daemon: the task instance through the scheduler first (killing a task instance
    # outright counts as a failure and the task would be restarted by RestartOnFailure), then
    # whatever is still running. -AnyFolder also covers copies of the project in other folders
    # (used while an update is being installed, when nothing may relaunch Tappo).
    param([string]$TaskName = 'WuwaTappoAutoChest', [switch]$AnyFolder)
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($task) { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }
    if ($AnyFolder) {
        $procs = @(Get-CimInstance Win32_Process |
            Where-Object { $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -like '*tappo_autochest*' })
    } else {
        $procs = @(Get-DaemonProcess)
    }
    foreach ($p in $procs) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host ('Stopped daemon PID ' + $p.ProcessId)
    }
    if ($procs.Count -eq 0) { Write-Host 'No daemon process was running.' }
    Start-Sleep -Seconds 2
}

function Resolve-TappoExe {
    # WuwaTappo.exe: the InstallLocation recorded by its own installer (it is stored quoted),
    # else the default install path.
    $keys = @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\WuwaTappo',
              'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\WuwaTappo',
              'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\WuwaTappo')
    foreach ($key in $keys) {
        if (Test-Path $key) {
            $location = (Get-ItemProperty $key -ErrorAction SilentlyContinue).InstallLocation
            if ($location) {
                $exe = Join-Path $location.Trim('"') 'WuwaTappo.exe'
                if (Test-Path $exe) { return $exe }
            }
        }
    }
    $exe = Join-Path $env:ProgramFiles 'WuwaTappo\WuwaTappo.exe'
    if (Test-Path $exe) { return $exe }
    throw 'WuwaTappo.exe was not found. Install WuwaTappo (the official desktop pet) first.'
}
