@echo off
rem Install: compatibility flag (so Tappo runs at normal privilege with the debug port),
rem the logon task, then start the daemon. Safe to run again at any time - for example after
rem moving or renaming this folder (the task stores absolute paths). ASCII-only file.
call "%~dp0tappo.bat" install
if errorlevel 1 echo [FAILED] See the messages above.
echo.
pause
