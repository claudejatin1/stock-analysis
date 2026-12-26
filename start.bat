@echo off
rem Starts MarketLab. In PowerShell:  .\start.bat --demo   See start.py for what it does.
setlocal
cd /d "%~dp0"
echo Looking for Python...
set "CHECK=import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 14))"
for %%V in (3.13 3.12 3.14 3.11) do (
    py -%%V -c "%CHECK%" >nul 2>nul && set "PY=py -%%V" && goto found
)
python -c "%CHECK%" >nul 2>nul && set "PY=python" && goto found
echo.
echo MarketLab needs Python 3.11, 3.12, 3.13 or 3.14, 64-bit.
echo Install 3.13 from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
echo Then open a new terminal and start again.
exit /b 1
:found
%PY% start.py %*
exit /b %ERRORLEVEL%
