@echo off
cd /d "%~dp0"

if not exist .venv (
    echo creating venv...
    python -m venv .venv
)

call .venv\Scripts\activate.bat

pip install -q -r requirements.txt

curl -s http://localhost:11434/api/tags > nul 2>&1
if errorlevel 1 (
    echo WARNING: ollama is not reachable at http://localhost:11434
    echo install it from https://ollama.com/download and run "ollama serve"
)

python pblc.py %*
