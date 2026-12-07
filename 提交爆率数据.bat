@echo off
rem Submit the de-identified drop-rate totals (python tappo.py submit) to the community server.
rem Shows exactly what will be sent and asks before sending. ASCII-only file: cmd.exe parses
rem .bat as ANSI/GBK and garbles UTF-8 text.
call "%~dp0tappo.bat" submit
if errorlevel 1 echo [FAILED] See the messages above.
echo.
pause
