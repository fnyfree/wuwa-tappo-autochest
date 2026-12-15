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

function Split-CommandLine {
    # Split a command line into tokens honouring double quotes, so paths with spaces
    # like "C:\Program Files\...\python.exe" "D:\my dir\tappo_autochest.py" survive.
    param([string]$CommandLine)
    $toks = @()
    $cur = ''
    $inQuote = $false
    foreach ($ch in $CommandLine.ToCharArray()) {
        if ($ch -eq '"') { $inQuote = -not $inQuote; $cur += $ch }
        elseif (($ch -eq ' ' -or $ch -eq "`t") -and -not $inQuote) {
            if ($cur -ne '') { $toks += $cur; $cur = '' } }
        else { $cur += $ch }
    }
    if ($cur -ne '') { $toks += $cur }
    return $toks
}

function Get-TokenFileName {
    # Base name of a (possibly quoted) token, without [IO.Path]::GetFileName: on PS 5.1
    # that throws for tokens containing characters illegal in paths (< > | and friends,
    # which command lines can absolutely contain). Regex fallback of the same semantics.
    param([string]$Token)
    $t = $Token.Trim('"')
    if ($t -match '[<>|]') { return $null }
    $m = [regex]::Match($t, '(?:^|[\\/])([^\\/]+)$')
    if ($m.Success) { return $m.Groups[1].Value }
    return $t
}

function Test-DaemonCommandLine {
    # Does this python command line run THE daemon script? Quote-aware token split,
    # then: skip the interpreter (python / python.exe / pythonw / pythonw.exe) and its
    # switches; -c and -m take a VALUE that is not a script, so the first of them ends
    # the scan as "not the daemon"; value-taking options like -X / -W / -E skip their
    # following argument. The first remaining token is the script - its base name must
    # be EXACTLY 'tappo_autochest.py'.
    param([string]$CommandLine)
    if (-not $CommandLine) { return $false }
    $toks = @(Split-CommandLine $CommandLine | ForEach-Object { $_.Trim('"') } |
        Where-Object { $_ -ne '' })
    $skipNext = $false
    foreach ($tok in $toks) {
        if ($skipNext) { $skipNext = $false; continue }
        $name = Get-TokenFileName $tok
        if ($name -eq $null) { return $false }
        if ($name -match '^python(w)?(\.exe)?$') { continue }
        if ($tok.StartsWith('-')) {
            # Case matters: -c / -m (and attached forms like -mpy_compile / -cprint(123))
            # mean "run code / a module", never the daemon script. Combined short options
            # ending in c/m (e.g. -Icprint(123), -Bm) also mean code/module. -X and -W take
            # a VALUE (skip the next argument); lowercase -x is a valueless switch. Attached
            # -X values (-Xtracemalloc) / -W values (-Wonce, -Wmodule) are consumed with
            # their option, so the next token stays the script.
            if ($tok -cmatch '^-[XW].+') { continue }   # -X/-W with ATTACHED value (-Xtracemalloc)
            if ($tok -cmatch '^-[A-Za-z]*[cm]') { return $false }   # any option cluster with c/m
            if ($tok -ceq '-X' -or $tok -ceq '-W') { $skipNext = $true }
            continue
        }
        return ($name -eq 'tappo_autochest.py')
    }
    return $false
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
            Where-Object { $_.Name -match '^python(w)?\.exe$' -and (Test-DaemonCommandLine $_.CommandLine) })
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
