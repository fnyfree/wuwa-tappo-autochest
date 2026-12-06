@echo off
rem Uninstall: remove the logon task, stop the daemon, remove the compatibility flag.
rem WuwaTappo itself and its data are not touched. ASCII-only file.
call "%~dp0tappo.bat" uninstall
if errorlevel 1 echo [FAILED] See the messages above.
echo.
pause
