@echo off
rem Installs what is missing, builds the interface and starts MarketLab.  start.bat --demo  uses sample data.
setlocal
cd /d "%~dp0"
where npm >nul 2>nul || (echo MarketLab needs Node.js 20 or newer: https://nodejs.org/ & exit /b 1)
if not exist .venv (
    py -3 -m venv .venv || python -m venv .venv || (echo MarketLab needs Python 3.11 or newer: https://www.python.org/downloads/ & exit /b 1)
)
.venv\Scripts\python -c "import sys; sys.exit(sys.version_info < (3, 11))" || (echo MarketLab needs Python 3.11 or newer. Install it and delete the .venv folder. & exit /b 1)
.venv\Scripts\python -m pip install -q -r backend\requirements.txt || exit /b 1
if not exist frontend\node_modules (cd frontend && call npm ci --no-audit --no-fund && cd .. || exit /b 1)
if not exist frontend\dist\index.html (cd frontend && call npm run build && cd .. || exit /b 1)
if not exist .env echo No .env file yet. Copy .env.example to .env, or use --demo.
set PYTHONPATH=backend
.venv\Scripts\python -m marketlab.main %*
