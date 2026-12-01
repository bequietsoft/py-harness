# py-harness
poor iron 'n' rich tokens

## Engineering goals
- 8 GB VRAM → 100+ tok/s sustained generation
- 50% of RAM and CPU stay free while running
- Commercial-grade code quality from small models
- Free models only — no subscriptions, no API bills
- No hype, just honest engineering

## Product goals
- Open-source
- Cross-platform
- Easily configurable
- Well-documented
- Self-optimizing
- Measurability
- User security
- Lightweight

## Requirements

- **Python 3.10+** — any OS: Windows, Linux, macOS
- **[Ollama](https://ollama.com/download)** — running locally on port 11434
- **GPU with 8 GB VRAM** — the engineering target; CPU-only also works, just slower
- **~2 GB free disk space** for the 1.7B model
- **Dependencies**: `pip install -r requirements.txt`

## Usage

1. Install [Ollama](https://ollama.com/download)

2. Run the init script for your platform:

    # Windows (cmd / PowerShell)
    init.bat

    # Linux / macOS / Git Bash
    chmod +x init.sh
    ./init.sh

   The script creates the venv, installs dependencies and starts the harness

3. Manual setup (if you prefer):

    git clone git@github.com:bequietsoft/py-harness.git
    cd py-harness
    python -m venv .venv
    source .venv/bin/activate        # Linux / macOS / Git Bash: .venv/Scripts/activate on Windows
    pip install -r requirements.txt
    python ph.py

## Keys
    --model    model name (default: lfm3:1.7b)
    --conf     path to config file
    --goal     set a coding goal for the session
    --help     show help

## Exit
    Type `exit`, `quit`, `bye` or press Ctrl+C — the harness shuts down cleanly
