# py-harness
simple harness for local ollama small models

# using

1. Install ollama:
    https://ollama.com/download
    test default local endpoint http://localhost:11434

2. Get model:
    ollama pull lfm3:1.7b
    or 
    ollama pull Mistral

3. Run script:
    cd /d/DEV/py-harness
    python -m venv .venv
    source .venv/Scripts/activate
    pip install requests
    python main.py