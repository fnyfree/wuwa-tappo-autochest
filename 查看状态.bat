@echo off
rem Read-only health check: Tappo, debug port, daemon, logon task, compatibility flag.
rem Prints the command to fix anything it finds. ASCII-only file.
call "%~dp0tappo.bat" status
echo.
pause
