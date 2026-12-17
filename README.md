Project "Developer Assistant" (py-harness), Python.
Local AI assistant with morph architecture:
- harness: task backlog planner with goals-based checks;
- tools: strict contracts and call validation;
- model: creativity, code, and tool selection;
- memory: own knowledge base on an Obsidian vault (headings, links, terms, BM25 ranking), MCP tool server, LSP server; vector RAG layer — next step;
- session: every step leaves a trace, the model receives the project
  structure and condensed notes instead of raw history;
- goal: sustained generation of 100+ tok/s on 8 GB VRAM, at a 4096-token
  context, fully local, with minimal loops on repetitive tasks.
MVP implemented, features in development: https://github.com/bequietsoft/py-harness

# py-harness
poor iron 'n' rich tokenz

# state
UNDER CONSTRUCTION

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
- Predictable ([TOCR](#tocr-predictable-by-design))
- User security
- Well-documented
- Awesome

## Requirements
- **Python 3.10+** — any OS: Windows, Linux, macOS
- **[Ollama](https://ollama.com/download)** — run locally on port 11434 or anyone you prefer
- **GPU with 8 GB VRAM** — the engineering target; CPU-only also works, just slower
- **~2 GB free disk space** for the 1.7B model
- **Dependencies**: `pip install -r requirements.txt`

## TOCR: Predictable by design
Every task is four letters: **T** (task), **O** (objects), **C** (connections),
**R** (machine-checkable result). R is known *before* work starts.

Solutions (O, C) form a space ranked by one metric: `E = M · f(n)²`
- **M** — mass: cost of building the solution (money, tokens, hours);
- **f(n)** — how that cost grows with load n.

The agent sweeps cards in E-order and stops at the first one that satisfies R.
Cheap wins at small n; past the crossover n* (computed, not guessed) the
robust card wins. Mass can be reduced (cache, reuse); complexity cannot.

Engine and details: [tocr-mvp/README.md](tocr-mvp/README.md).

## Usage
1. Install [Ollama](https://ollama.com/download)
2. Run the init script for your platform:

    **Linux / macOS / Git Bash**
    chmod +x init.sh
    ./init.sh

    **Windows** (cmd / PowerShell)
    init.bat

   The script creates the venv, installs dependencies and starts the harness

3. Or manual setup:
    git clone git@github.com:bequietsoft/py-harness.git
    cd py-harness
    
    python -m venv .venv
    source .venv/bin/activate # Linux / macOS / Git Bash: .venv/Scripts/activate on Windows
    pip install -r requirements.txt
    
## 4. Run
    python ph.py
