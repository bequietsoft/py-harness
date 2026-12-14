#!/usr/bin/env bash
set -e

echo "Current directory: $(pwd)"
echo "Python version: $(python --version)"

cd "$(dirname "$0")"

# create venv if missing
if [ ! -d .venv ]; then
    echo "creating venv..."
    python -m venv .venv
else
    echo ".venv already exists"
fi

echo "Activating virtual environment..."
if [ -f .venv/bin/activate ]; then
    source .venv/bin/activate      # Linux / macOS
else
    source .venv/Scripts/activate  # Git Bash on Windows
fi

echo "Installing dependencies..."
pip install -q -r requirements.txt

# check ollama is alive
if ! curl -s http://localhost:11434/api/tags > /dev/null; then
    echo "WARNING: ollama is not reachable at http://localhost:11434"
    echo "install it from https://ollama.com/download and run 'ollama serve'"
fi

echo "Running script..."
python src/ph.py "$@"
