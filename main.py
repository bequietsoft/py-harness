import requests
import json

BASE = "http://localhost:11434"
MAX_CONTEXT_LEN = 64000

# init model
def ensure_model(name: str):
    r = requests.get(f"{BASE}/api/tags", timeout=5)
    r.raise_for_status()
    installed = [m["name"] for m in r.json()["models"]]
    if name not in installed:
        print(f"model {name} not found, downloadig...")
        requests.post(f"{BASE}/api/pull", json={"name": name}, stream=True)

ensure_model("lfm3:1.7b")

history = [{"role": "system", "content": "You are С++ repetitor."}]

# main loop
while True:
    user_input = input("user: ").strip()
    if not user_input or user_input == "exit":
        break

    history.append({"role": "user", "content": user_input})

    payload = {
        "model": "lfm3:1.7b",
        "messages": history,
        "stream": True,
        "options": {"temperature": 0.7, "num_ctx": 4096},
    }

    print("model: ", end="")
    reply = ""
    with requests.post(f"{BASE}/api/chat", json=payload, stream=True, timeout=120) as r:
        for line in r.iter_lines():
            if not line:
                continue

            chunk = json.loads(line)
            piece = chunk["message"]["content"]
            print(piece, end="", flush=True)

            reply += piece
    print()

    history.append({"role": "assistant", "content": reply})

    print("context size:", len(history), "\n")
