@echo off
rem Show the last 60 lines of the daemon log. ASCII-only file.
call "%~dp0tappo.bat" log -n 60
echo.
pause
