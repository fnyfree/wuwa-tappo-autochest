@echo off
rem Command dispatcher for tappo.py: finds Python, then runs the requested command.
rem   tappo.bat install ^| uninstall ^| start ^| stop ^| restart ^| status ^| log ^| stats ^| report ^| export ^| submit ^| community ^| config ^| update ^| run
rem The double-click .bat files next to this one call into it. ASCII-only file: cmd.exe parses
rem .bat as ANSI/GBK and garbles UTF-8 text.
rem Tries "python" first (python.org installer with "Add python.exe to PATH" ticked), then the
rem "py" launcher. Exit code 9009 is the Microsoft Store alias stub, which is not a real Python.
setlocal
set "SCRIPT=%~dp0tappo.py"
where python >nul 2>nul
if errorlevel 1 goto trypy
python "%SCRIPT%" %*
if not errorlevel 9009 exit /b %errorlevel%
:trypy
where py >nul 2>nul
if errorlevel 1 goto nopython
py -3 "%SCRIPT%" %*
exit /b %errorlevel%
:nopython
echo [FAILED] Python 3 was not found.
echo         Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
echo         then run this again.
exit /b 1
