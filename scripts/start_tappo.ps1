# Launch WuwaTappo with the WebView2 CDP debug port enabled (called by tappo_autochest.py).
# NOTE: keep this file ASCII-only. Windows PowerShell 5.1 reads BOM-less .ps1 as
# ANSI/GBK, and non-ASCII comments corrupt the parser (missing-brace errors).
# Requires the RUNASINVOKER compat flag on WuwaTappo.exe (HKCU AppCompatFlags\Layers),
# otherwise the exe elevates and loses this env var. `python tappo.py install` sets that flag
# (and the daemon refuses to launch without it, so no UAC prompt pops up).
param([string]$Exe = '')
$ErrorActionPreference = 'Stop'    # a failed launch must fail the script, not exit 0 silently
. (Join-Path $PSScriptRoot 'common.ps1')
if (-not $Exe) { $Exe = Resolve-TappoExe }

# Refuse to launch without the compat flag: the exe would ask for administrator rights (UAC
# prompt), run without the debug port, and the daemon could neither attach to it nor close it.
$flag = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers' -ErrorAction SilentlyContinue).$Exe
if (-not $flag -or $flag -notmatch 'RUNASINVOKER') {
    Write-Host '[FAILED] The RUNASINVOKER compatibility flag is not set for WuwaTappo.exe.'
    Write-Host '         Without it Tappo would ask for administrator rights and run without the debug port.'
    Write-Host '         Fix: run  python tappo.py install'
    exit 2
}

# Process-scoped: only this PowerShell process and the Tappo it starts see it.
# The DevTools server it enables listens on loopback only (127.0.0.1 / [::1]).
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = '--remote-debugging-port=9223'

$running = Get-Process -Name WuwaTappo -ErrorAction SilentlyContinue
if ($running) {
    Write-Host 'Tappo already running, skip launch.'
    exit 0
}

Start-Process $exe
Write-Host 'Tappo launched with debug port 9223.'
