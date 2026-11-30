# py-harness
simple harness for local ollama provider

# using

1. Install ollama
    https://ollama.com/download
    test default endpoint http://localhost:11434

2. Get lfm3:1.7b
    ollama pull lfm3:1.7b

3. Run script
    cd /d/DEV/py-harness
    python -m venv .venv
    source .venv/Scripts/activate
    pip install requests
    python main.py