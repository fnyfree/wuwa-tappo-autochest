# Finish a stuck WuwaTappo official update. ASCII-only file (PowerShell 5.1 GBK parse rule).
#
# Why updates get stuck: Tappo runs at normal privilege (RUNASINVOKER, needed for the debug
# port), so the installer it launches is NOT elevated and cannot write to Program Files
# (installer-shell-debug.log: INSTALL_FILE_REPLACE_FAILED; the installer window wrongly blames
# a "file in use"). Doing the same install with admin rights works, but the installer then
# relaunches Tappo with admin rights too, which the daemon can neither close nor attach to.
# So, in one UAC prompt:
#   1. stop the daemon, so it does not relaunch Tappo in the middle of the install
#   2. elevated: close Tappo -> verify the installer -> run it -> close the admin-rights Tappo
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

$code = 1
try {
    # 1. stop the daemon: every copy, not only this folder's - nothing may relaunch Tappo
    #    while the installer is replacing its files. Inside the try on purpose: if anything
    #    after this point throws (CIM hiccups, version probe, UAC declined...), the finally
    #    below still brings the daemon back; a daemon stopped by a half-failed update script
    #    is exactly the outage this script exists to prevent.
    Stop-Daemon -TaskName $TaskName -AnyFolder

    # 2. newest downloaded installer that is newer than what is installed.
    #    Pick by [version] descending first, then by LastWriteTime descending (same version:
    #    the later download wins). "foreach" statement on purpose: an assignment inside
    #    ForEach-Object { } only changes a local copy. The wildcard must cover the file name
    #    too: a wildcarded directory path alone returns the directories themselves.
    $installedVersion = Get-Version (Get-Item $installedExe).VersionInfo.ProductVersion
    $candidates = @()
    foreach ($f in @(Get-ChildItem (Join-Path $env:TEMP 'Wuwa Tappo-*-updater-*\*-installer.exe') -ErrorAction SilentlyContinue)) {
        $v = Get-Version $f.Name
        if ($v -and $installedVersion -and $v -gt $installedVersion) {
            $candidates += [pscustomobject]@{ File = $f; Ver = $v }
        }
    }
    $pending = $null
    if ($candidates.Count -gt 0) {
        $pending = ($candidates |
            Sort-Object -Property @{ Expression = 'Ver'; Descending = $true },
                                @{ Expression = { $_.File.LastWriteTime }; Descending = $true } |
            Select-Object -First 1).File
    }
    Write-Host ('Installed version: ' + $installedVersion)
    if ($pending) { Write-Host ('Pending installer: ' + $pending.FullName) }
    else { Write-Host 'No downloaded installer is newer than the installed version; nothing to install.' }

    # 3. elevated part (one UAC prompt). -PassThru + ExitCode: the elevated script refuses
    #    unsigned / wrongly-signed installers with a non-zero exit code, and that must fail
    #    this whole script instead of being mistaken for success.
    $elevated = Join-Path $PSScriptRoot 'apply_update_elevated.ps1'
    $argList = '-NoProfile -ExecutionPolicy Bypass -File "' + $elevated + '" -Exe "' + $installedExe + '"'
    if ($pending) { $argList += ' -Installer "' + $pending.FullName + '"' }
    $proc = Start-Process -FilePath 'powershell.exe' -ArgumentList $argList -Verb RunAs -Wait -PassThru
    if ($proc.ExitCode -ne 0) {
        Write-Host ('[FAILED] The elevated step exited with code ' + $proc.ExitCode + '. See ' + $log)
        if ($proc.ExitCode -eq 2) {
            Write-Host 'The installer did not pass the official-publisher Authenticode check - nothing was executed.'
            Write-Host 'Download the update inside Tappo itself, or double-click the installer manually after checking it.'
        } elseif ($proc.ExitCode -eq 3) {
            Write-Host 'The installer did not match the expected SHA-256 hash - nothing was executed.'
        }
    } else {
        $now = Get-Version (Get-Item $installedExe).VersionInfo.ProductVersion
        if ($pending -and $now -le $installedVersion) {
            Write-Host ('[FAILED] Version is still ' + $now + ' - the install did not complete. See ' + $log)
        } else {
            Write-Host ('Done. Installed version: ' + $now)
            $code = 0
        }
    }
    if (Test-Path $log) {
        Write-Host '--- elevated step log (newest last) ---'
        Get-Content $log -Tail 10 -Encoding UTF8 | ForEach-Object { Write-Host ('  ' + $_) }
    }
} catch {
    Write-Host ('[FAILED] The elevated step did not run: ' + $_.Exception.Message)
    Write-Host 'If you cancelled the UAC prompt, run this again and click Yes.'
    if (Test-Path $log) {
        Write-Host '--- elevated step log (newest last) ---'
        Get-Content $log -Tail 10 -Encoding UTF8 | ForEach-Object { Write-Host ('  ' + $_) }
    }
} finally {
    # 4. no matter what happened above - install succeeded, was refused, or threw - bring the
    #    daemon back (it relaunches Tappo with the debug port). A failed update must not
    #    leave the machine without autochest.
    try {
        & (Join-Path $PSScriptRoot 'daemon.ps1') -Action start -TaskName $TaskName -PythonW $PythonW
    } catch {
        Write-Host ('[WARN] Could not restart the daemon: ' + $_.Exception.Message)
        Write-Host 'Start it manually: double-click restart-daemon bat, or run: python tappo.py start'
    }
}
exit $code
