# py-pblc
fast harness for public
```poor iron 'n' rich tokenz```

## Engineering goals
- 8 GB VRAM → 100+ tok/s sustained generation
- Keep 50% of RAM and CPU free while running
- Deliver commercial-grade code quality from a small model
- Free models only - no subscriptions, no API bills
- No hype, just honest engineering

## Project goals
- Open-source
- Cross-platform
- Lightweight
- Fast
- Easily configurable
- Self-optimizing
- Measurable
- Predictable
- User security
- Well-documented
- Awesome

## Requirements
- **Python 3.10+** — any OS: Windows, Linux, macOS
- **[Ollama](https://ollama.com/download)** — run locally on port 11434 or anyone you prefer
- **GPU with 8 GB VRAM** — the engineering target; CPU-only also works, just slower
- **~2 GB free disk space** for the 1.7B model
- **Dependencies**: `pip install -r requirements.txt`

## Usage
1. Install [Ollama](https://ollama.com/download)
2. Run the init script for your platform:

    # Linux / macOS / Git Bash
    chmod +x init.sh
    ./init.sh

    # Windows (cmd / PowerShell)
    init.bat

   The script creates the venv, installs dependencies and starts the harness

3. Or manual setup:
    git clone git@github.com:bequietsoft/py-pblc.git
    cd py-pblc
    
    python -m venv .venv
    source .venv/bin/activate # Linux / macOS / Git Bash: .venv/Scripts/activate on Windows
    pip install -r requirements.txt
    
## 4. Run
    python pblc.py [--config cnf.json] goal_text

