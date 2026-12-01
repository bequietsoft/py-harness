import subprocess
import tempfile
import os
import sys
import argparse
import requests
import json
import time
import re

C_SYS = "\033[38;5;180m" # песочный
C_RAW = "\033[90m"       # т.серый
C_MDL = "\033[38;5;214m" # оранжевый
C_USR = "\033[38;5;114m" # салатовый
C_ERR = "\033[38;5;196m" # красный
C_RST = "\033[0m"        # по умолчанию
C_WRN = "\033[38;5;226m" # жёлтый

MODEL         = "lfm3:1.7b"
ENDPOINT      = "http://localhost:11434"
MAX_HISTORY   = 20
MAX_AUTO_RUNS = 2


def parse_args():
    p = argparse.ArgumentParser(prog="py-harness")
    p.add_argument("--model", default=MODEL, help="ollama model name")
    p.add_argument("--conf", help="path to config file [UNDER CONSTRUCTION]")
    p.add_argument("--goal", help="session goal for the tutor [UNDER CONSTRUCTION]")
    return p.parse_args()

def ensure_model():
    try:
        r = requests.get(f"{ENDPOINT}/api/tags", timeout=5)
        r.raise_for_status()
        installed = [m["name"] for m in r.json()["models"]]
        if MODEL not in installed:
            print(f"model {MODEL} not found, downloading...")
            with requests.post(f"{ENDPOINT}/api/pull", json={"name": MODEL}, stream=True) as pull:
                for line in pull.iter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if "error" in data:
                        raise RuntimeError(data["error"])
                    if data.get("done"):
                        break
    except requests.ConnectionError:
        print("ERROR: ollama is not reachable at http://localhost:11434")
        print("install it from https://ollama.com/download and run 'ollama serve'")
        return False
    return True

def check_capabilities():
    caps = requests.post(f"{ENDPOINT}/api/show", json={"name": MODEL}).json()
    print(f"{C_SYS}ep: {ENDPOINT}")
    print(f"model: {MODEL}")
    print(f"caps: {caps.get('capabilities')}{C_RST}\n")
    return "tools" in caps.get("capabilities", [])

def trim_history(history):
    if len(history) <= MAX_HISTORY:
        return history
    return [history[0]] + history[-(MAX_HISTORY - 1):]

def make_payload(history):
    return {
        "model":  MODEL,
        "format": SYSTEM_SCHEMA,
        "stream": True,
        "think":  False,
        "messages": trim_history(history),
        "options": {
            "temperature": 0.2, 
            "num_ctx": 4096
        },
    }

class Stats:
    """Накопитель телеметрии одного запроса."""

    def __init__(self):
        self.t_start = None
        self.t_last = 0.0
        self.n_tokens = 0
        self.live_rate = None
        self.meta = {}
        self.total = 0.0

    def tick(self):
        """Учесть один поступивший токен."""
        self.n_tokens += 1
        now = time.perf_counter()
        if self.t_start is None:
            self.t_start = now
            self.t_last = now
        elif now - self.t_last >= 1.0:
            self.live_rate = self.n_tokens / (now - self.t_start)
            self.t_last = now

    def finish(self):
        """Завершить замер — вызвать после конца стрима."""
        if self.t_start is not None:
            self.total = time.perf_counter() - self.t_start

    def print(self, context_size):
        gen_s = self.meta.get("eval_duration", 0) / 1e9
        gen_n = self.meta.get("eval_count", 0)
        pr_s = self.meta.get("prompt_eval_duration", 0) / 1e9
        pr_n = self.meta.get("prompt_eval_count", 0)

        parts = []
        if gen_n and gen_s:
            parts.append(f"gen: {gen_n / gen_s:.1f} tok/s")
        if self.live_rate is not None:
            parts.append(f"live: {self.live_rate:.1f} tok/s")
        if pr_n and pr_s:
            parts.append(f"prompt: {pr_n / pr_s:.1f} tok/s")

        parts.append(f"context: {context_size} ")
        parts.append(f"wall time: {self.total:.2f}s")
        if parts:
            print(f"{C_RAW}{' | '.join(parts)}{C_RST}")

def stream_chat(history):
    """
    Отправить запрос и напечатать ответ по мере генерации.
    Возвращает (полный_ответ, stats).
    """

    stats = Stats()
    reply = ""
    with requests.post(
        f"{ENDPOINT}/api/chat", 
        json = make_payload(history),
        stream = True, timeout = 120) as r:

        for line in r.iter_lines():
            if not line:
                continue
            chunk = json.loads(line)
            piece = chunk["message"]["content"]
            print(piece, end="", flush=True)
            reply += piece

            stats.tick()
            if chunk.get("done"):
                stats.meta = chunk

    stats.finish()
    print()
    return reply, stats

def parse_reply(raw: str) -> dict:
    reply = json.loads(raw)

    if not isinstance(reply, dict):
        raise ValueError("reply is not an object")

    if reply.get("tool") not in TOOLS:
        raise ValueError(f"unknown tool: {reply.get('tool')!r}")
    
    if not isinstance(reply.get("answer"), str):
        raise ValueError("field 'answer' must be a string")
    
    reply["content"] = reply.get("content") or ""

    if reply["tool"] in ("message", "read", "edit"):
        reply["content"] = ""   # инвариант: не write/execute — содержимого нет

    return reply

def run_cpp_code(code: str, timeout_compile: int = 30, timeout_run: int = 10) -> str:
    """Скомпилировать и выполнить C++-сниппет. Возвращает текст отчёта."""
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "main.cpp")
        exe = os.path.join(tmp, "main.exe" if os.name == "nt" else "main")
        with open(src, "w", encoding="utf-8") as f:
            f.write(code)

        try:
            cp = subprocess.run(
                ["g++", "-std=c++17", "-O0", src, "-o", exe],
                capture_output=True, text=True, timeout=timeout_compile,
            )
        except FileNotFoundError:
            return "error: g++ not found on PATH"
        except subprocess.TimeoutExpired:
            return f"error: compilation exceeded {timeout_compile}s"

        if cp.returncode != 0:
            return f"compilation failed:\n{cp.stderr}"

        try:
            rp = subprocess.run(
                [exe],
                capture_output=True, text=True, timeout=timeout_run, input="",
            )
        except subprocess.TimeoutExpired:
            return f"runtime error: exceeded {timeout_run}s limit"

        report = f"exit code: {rp.returncode}"
        if rp.stdout:
            report += f"\nstdout:\n{rp.stdout}"
        if rp.stderr:
            report += f"\nstderr:\n{rp.stderr}"
        return report

def strip_fences(text: str) -> str:
    return re.sub(
        r"^\s*```[a-z]*\n?|```\s*$", "", text, flags=re.MULTILINE
    ).strip()

TOOLS = ["message", "read", "write", "edit", "execute"]

SYSTEM_SCHEMA = {
    "type": "object",
    "properties": {

        "tool": {
            "type": "string",
            "enum": TOOLS,
        },

        "target": {
            "type": "string",
            "description": "Path or URL."
        },

        "content": {
            "type": "string", 
            "description": "Code or text"
        },

        "answer": {
            "type": "string", 
            "description": "Simple brief one short sentence."
                           "Never include code here."
        }
    },
    
    "required": ["tool", "answer", "target", "content"],
}

SYSTEM_PROMPT = (
    "You are a fast coding assistant. "
    "Reply with exactly one tool call as JSON. "
    "Tools: "
    "message (plain talk, 'content' field is empty), "
    "write (return full program code in 'content' field), "
    "execute (run the code in 'target' field), "
    "read (not implemented — use message), "
    "edit (not implemented — use message). "
    "Never put plain text or markdown fences in the 'content' field."
)


def main():
    global MODEL
    args = parse_args()
    MODEL = args.model

    if not ensure_model() or not check_capabilities(): 
        sys.exit(1)

    history = [{ "role": "system", "content": SYSTEM_PROMPT }]
    auto_runs = 0

    try:
        while True:

            try:
                user_input = input(f"{C_USR}user: {C_RST}").strip()
            except (KeyboardInterrupt, EOFError):
                print(f"\r{C_MDL}model: {C_RST} bye")
                break
            if not user_input or user_input.lower() in ("exit", "quit", "bye"):
                break

            history.append({"role": "user", "content": user_input})
            auto_runs = 0
            prev_code = None

            
            while True:  
                print(f"{C_RAW}raw: ", end="")
                try:
                    raw, stats = stream_chat(history)
                    parsed = parse_reply(raw)
                except (ValueError, KeyError) as e:
                    print(f"\n{C_ERR}invalid reply: {e}{C_RST}\n")
                    break

                stats.print(len(history))
                content = parsed["content"]

                print(f"{C_MDL}model: {C_RST}{parsed['answer']}")
                if content:
                    print(f"{C_RAW}content:\n{content}{C_RST}")

                if parsed["tool"] in ("write", "execute") and content \
                        and content != prev_code and auto_runs < MAX_AUTO_RUNS:
                    auto_runs += 1
                    prev_code = content
                    run_report = run_cpp_code(strip_fences(content))
                    print(f"{C_RAW}run {auto_runs}:\n{run_report}{C_RST}\n")

                    history.append({"role": "assistant", "content": raw})
                    history.append({
                        "role": "user",
                        "content": f"tool result:\n{run_report}\n"
                                   "Explain the result briefly (max 256 chars).",
                    })
                    continue

                history.append({"role": "assistant", "content": raw})
                break

            print()

    except KeyboardInterrupt:
        print(f"\n{C_MDL}model: {C_RST}interrupted, bye")


if __name__ == "__main__":
    main()
