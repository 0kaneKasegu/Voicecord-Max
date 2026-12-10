@echo off
rem Starts Voicecord Max on Windows: double-click this file. The first run sets everything up
rem and asks for your settings. Any arguments are passed on: start.bat --setup
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 run.py %*
    goto :finished
)
where python >nul 2>nul
if %errorlevel%==0 (
    python run.py %*
    goto :finished
)
set EXITCODE=9009

:finished
if not defined EXITCODE set EXITCODE=%errorlevel%
if "%EXITCODE%"=="0" exit /b 0
echo.
rem 9009: no python.exe at all; 103: the py launcher found no Python 3
if "%EXITCODE%"=="9009" goto :nopython
if "%EXITCODE%"=="103" goto :nopython
echo Voicecord Max stopped with an error. Exit code: %EXITCODE%
goto :wait

:nopython
echo Python 3.11 or newer is needed: https://www.python.org/downloads/
echo In the installer, tick "Add python.exe to PATH", then double-click this file again.

:wait
pause
exit /b %EXITCODE%
