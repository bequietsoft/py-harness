#!/usr/bin/env bash
set -e

cd "$(dirname "$0")"

# create venv if missing
if [ ! -d .venv ]; then
    echo "creating venv..."
    python3 -m venv .venv
fi

# activate
if [ -f .venv/bin/activate ]; then
    source .venv/bin/activate      # Linux / macOS
else
    source .venv/Scripts/activate  # Git Bash on Windows
fi

pip install -q -r requirements.txt

# check ollama is alive
if ! curl -s http://localhost:11434/api/tags > /dev/null; then
    echo "WARNING: ollama is not reachable at http://localhost:11434"
    echo "install it from https://ollama.com/download and run 'ollama serve'"
fi

python pblc.py "$@"
