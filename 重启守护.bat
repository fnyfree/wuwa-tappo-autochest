@echo off
rem Restart the daemon (stops the old instance, starts a new one; Tappo is left alone).
rem Use this after editing config.json or when the log has stopped updating. ASCII-only file.
call "%~dp0tappo.bat" restart
if errorlevel 1 echo [FAILED] See the messages above.
echo.
pause
