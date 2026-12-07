@echo off
rem Build the loot report (tappo_report.html) and open it in the default browser.
rem ASCII-only file: cmd.exe parses .bat as ANSI/GBK and garbles UTF-8 text.
call "%~dp0tappo.bat" report
if errorlevel 1 (
    echo.
    pause
)
