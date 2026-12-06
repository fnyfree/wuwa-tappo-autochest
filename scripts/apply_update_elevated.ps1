# Elevated half of apply_update.ps1 (it starts this file with "Run as administrator").
# ASCII-only file. Everything reported here is also appended to tappo_update.log in the
# project root, because this window closes as soon as the work is done.
param([string]$Installer = '', [string]$Exe = '')

if (-not $Exe) { $Exe = Join-Path $env:ProgramFiles 'WuwaTappo\WuwaTappo.exe' }
$log = Join-Path (Split-Path -Parent $PSScriptRoot) 'tappo_update.log'
function Say([string]$msg) {
    $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + '  ' + $msg
    Write-Host $line
    Add-Content -Path $log -Value $line -Encoding UTF8
}

function Stop-Tappo {
    taskkill /IM WuwaTappo.exe 2>$null | Out-Null       # gentle first: lets the app flush its state
    Start-Sleep -Seconds 3
    taskkill /F /IM WuwaTappo.exe 2>$null | Out-Null
    Start-Sleep -Seconds 2
}

Say '=== apply_update (elevated) ==='
Say 'Closing WuwaTappo...'
Stop-Tappo
# the stuck installer window holds the app's debug port (it inherited the env var); close it
Get-Process | Where-Object { $_.ProcessName -like 'Wuwa Tappo*installer*' } | ForEach-Object {
    Say ('Closing installer window PID ' + $_.Id)
    Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
}
if ($Installer) {
    Say ('Running installer: ' + $Installer)
    # Same switches Tappo itself uses when it launches the installer: /P progress UI, /UPDATE,
    # /OTAEXE the app to relaunch, /ARGS. No /S here: silent mode leaves a ghost window.
    $installerArgs = '/P /UPDATE /OTAEXE="' + $Exe + '" /ARGS'
    $p = Start-Process -FilePath $Installer -ArgumentList $installerArgs -WorkingDirectory (Split-Path -Parent $Installer) -PassThru
    if ($p.WaitForExit(600000)) { Say ('Installer finished, exit code ' + $p.ExitCode) }
    else { Say 'Installer still running after 10 minutes; leaving its window open.' }
    # the installer relaunches Tappo with admin rights (inherited); the daemon can neither
    # close nor attach to that instance - so close it while we are still elevated
    Say 'Closing the admin-rights WuwaTappo relaunched by the installer...'
    Stop-Tappo
}
Say 'Elevated part done.'
