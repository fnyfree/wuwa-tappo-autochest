@echo off
rem Show the community drop-rate totals (python tappo.py community). Downloads numbers only.
rem ASCII-only file: cmd.exe parses .bat as ANSI/GBK and garbles UTF-8 text.
call "%~dp0tappo.bat" community
if errorlevel 1 echo [FAILED] See the messages above.
echo.
pause
