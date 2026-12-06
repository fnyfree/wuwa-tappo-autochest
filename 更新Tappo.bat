@echo off
rem Finish a WuwaTappo official update that got stuck.
rem Tappo runs at normal privilege (needed for the debug port), so the installer it launches
rem is not elevated and cannot write to Program Files. This re-runs the downloaded installer
rem with admin rights (one UAC prompt - click Yes), closes the admin-rights Tappo the installer
rem relaunches, then restarts the daemon. Safe to run again after a finished update: it then
rem only closes the admin-rights instance. ASCII-only file.
call "%~dp0tappo.bat" update
if errorlevel 1 echo [FAILED] See the messages above.
echo.
pause
