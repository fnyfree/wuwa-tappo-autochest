# Finish a stuck WuwaTappo official update. ASCII-only file (PowerShell 5.1 GBK parse rule).
#
# Why updates get stuck: Tappo runs at normal privilege (RUNASINVOKER, needed for the debug
# port), so the installer it launches is NOT elevated and cannot write to Program Files
# (installer-shell-debug.log: INSTALL_FILE_REPLACE_FAILED; the installer window wrongly blames
# a "file in use"). Doing the same install with admin rights works, but the installer then
# relaunches Tappo with admin rights too, which the daemon can neither close nor attach to.
# So, in one UAC prompt:
#   1. stop the daemon, so it does not relaunch Tappo in the middle of the install
#   2. elevated: close Tappo -> run the downloaded installer -> close the admin-rights Tappo
#   3. restart the daemon, which relaunches Tappo the right way
# If the update is already installed, step 2 only closes the admin-rights instance.
param(
    [string]$TaskName = 'WuwaTappoAutoChest',
    [string]$PythonW = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')
$log = Join-Path $script:ProjectRoot 'tappo_update.log'
$installedExe = Resolve-TappoExe

function Get-Version([string]$text) {
    if ($text -match '(\d+)\.(\d+)\.(\d+)') { return [version]($Matches[1] + '.' + $Matches[2] + '.' + $Matches[3]) }
    return $null
}

# 1. stop the daemon: every copy, not only this folder's - nothing may relaunch Tappo while
#    the installer is replacing its files
Stop-Daemon -TaskName $TaskName -AnyFolder

# 2. newest downloaded installer that is newer than what is installed
$installedVersion = Get-Version (Get-Item $installedExe).VersionInfo.ProductVersion
$pending = $null
# foreach statement on purpose: an assignment inside ForEach-Object { } only changes a local copy.
# The wildcard must cover the file name too: a wildcarded directory path alone returns the
# directories themselves, not their contents.
foreach ($f in @(Get-ChildItem (Join-Path $env:TEMP 'Wuwa Tappo-*-updater-*\*-installer.exe') -ErrorAction SilentlyContinue)) {
    $v = Get-Version $f.Name
    if ($v -and $installedVersion -and $v -gt $installedVersion -and -not ($pending -and $pending.LastWriteTime -ge $f.LastWriteTime)) {
        $pending = $f
    }
}
Write-Host ('Installed version: ' + $installedVersion)
if ($pending) { Write-Host ('Pending installer: ' + $pending.FullName) }
else { Write-Host 'No downloaded installer is newer than the installed version; nothing to install.' }

# 3. elevated part (one UAC prompt)
$elevated = Join-Path $PSScriptRoot 'apply_update_elevated.ps1'
$argList = '-NoProfile -ExecutionPolicy Bypass -File "' + $elevated + '" -Exe "' + $installedExe + '"'
if ($pending) { $argList += ' -Installer "' + $pending.FullName + '"' }
$code = 1
try {
    Start-Process -FilePath 'powershell.exe' -ArgumentList $argList -Verb RunAs -Wait
    $now = Get-Version (Get-Item $installedExe).VersionInfo.ProductVersion
    if ($pending -and $now -le $installedVersion) {
        Write-Host ('[FAILED] Version is still ' + $now + ' - the install did not complete. See ' + $log)
    } else {
        Write-Host ('Done. Installed version: ' + $now)
        $code = 0
    }
} catch {
    Write-Host ('[FAILED] The elevated step did not run: ' + $_.Exception.Message)
    Write-Host 'If you cancelled the UAC prompt, run this again and click Yes.'
}
if (Test-Path $log) {
    Write-Host '--- elevated step log (newest last) ---'
    Get-Content $log -Tail 10 -Encoding UTF8 | ForEach-Object { Write-Host ('  ' + $_) }
}

# 4. always bring the daemon back (it relaunches Tappo with the debug port)
& (Join-Path $PSScriptRoot 'daemon.ps1') -Action start -TaskName $TaskName -PythonW $PythonW
exit $code
