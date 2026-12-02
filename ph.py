__version__ = "0.1.0"

import subprocess
import tempfile
import os
import sys
import argparse
import requests
import json
import time
import re

from types import SimpleNamespace

C_SYS = "\033[38;5;180m" # песочный
C_RAW = "\033[90m"       # т.серый
C_MDL = "\033[38;5;214m" # оранжевый
C_USR = "\033[38;5;114m" # салатовый
C_ERR = "\033[38;5;196m" # красный
C_RST = "\033[0m"        # по умолчанию
C_WRN = "\033[38;5;226m" # жёлтый

cnf = SimpleNamespace(
    endpoint = "http://localhost:11434",
    model = "lfm3:1.7b",
    max_context_pairs = 20,
    max_auto_runs = 3,
    tools = ["message", "read", "write", "edit", "execute"],
    context = [],
    
    temperature = 0.2,
    num_ctx = 4096
)

def load_config(path: str):
    with open(path, encoding="utf-8") as f:
        user = json.load(f)
    for key, value in user.items():
        if not hasattr(cnf, key):
            print(f"warning: unknown config key {key!r} ignored")
            continue
        setattr(cnf, key, value)

def parse_args():
    p = argparse.ArgumentParser(prog="py-harness")
    p.add_argument("--conf", help="path to config file ")
    # p.add_argument("--model", default=MODEL, help="ollama model name [UNDER CONSTRUCTION]")
    # p.add_argument("--goal", help="session goal for the tutor [UNDER CONSTRUCTION]")
    return p.parse_args()

def ensure_model():
    try:
        res = requests.get(f"{cnf.endpoint}/api/tags", timeout=5)
        res.raise_for_status()
        installed_models = [m["name"] for m in res.json()["models"]]
        if cnf.model not in installed_models:
            print(f"model {cnf.model} not found, downloading...")
            with requests.post(f"{cnf}/api/pull", json={"name": cnf.model}, stream=True) as pull:
                for line in pull.iter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if "error" in data:
                        raise RuntimeError(data["error"])
                    if data.get("done"):
                        break
    except requests.ConnectionError:
        print("ERROR: ollama is not reachable at {cnf.endpoint}")
        return False
    return True

def check_capabilities():
    caps = requests.post(f"{cnf.endpoint}/api/show", json={"name": cnf.model}).json()
    print(f"{C_SYS}endpoint: {cnf.endpoint}")
    print(f"{C_SYS}model:    {cnf.model}")
    print(f"{C_SYS}caps:     {caps.get('capabilities')}{C_RST}\n")
    return "tools" in caps.get("capabilities", [])

def trim_context(context):
    if len(context) <= cnf.max_context_pairs:
        return context
    return [context[0]] + context[-(cnf.max_context_pairs - 1):]

def make_payload(context):
    return {
        "model":  cnf.model,
        "format": SYSTEM_SCHEMA,
        "stream": True,
        "think":  False,
        "messages": trim_context(context),
        "options": {
            "temperature": cnf.temperature, 
            "num_ctx": cnf.num_ctx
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
        f"{cnf.endpoint}/api/chat", 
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

    if reply.get("tool") not in cnf.tools:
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

SYSTEM_SCHEMA = {
    "type": "object",

    "properties": {

        "tool": {
            "type": "string",
            "enum": cnf.tools,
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
    "You are a fastest and perfect accurate coding assistant. "
    "Reply with exactly one tool call as JSON. "
    "Tools: "
    "message (plain talk, 'content' field is empty), "
    "write (return full program code in 'content' field), "
    "execute (run the code in 'target' field), "
    "read (not implemented — use message), "
    "edit (not implemented — use message). "
    # "Never put plain text or markdown fences in the 'content' field."
)

def init(): 
    args = parse_args() # py.ph [--config file.json] goal_text
    if args.conf:
        load_config(args.conf)
    if not ensure_model() or not check_capabilities():
        sys.exit(1)

def main():
    init()
    
    cnf.context = [{ "role": "system", "content": SYSTEM_PROMPT }]

    try:
        while True:

            try:
                user_input = input(f"{C_USR}user: {C_RST}").strip()
            except (KeyboardInterrupt, EOFError):
                print(f"\r{C_MDL}model: {C_RST} bye")
                break
            if not user_input or user_input.lower() in ("exit", "quit", "bye"):
                break

            cnf.context.append({"role": "user", "content": user_input})

            auto_runs = 0
            prev_code = None

            
            while True:  
                print(f"{C_RAW}raw: ", end="")
                try:
                    raw, stats = stream_chat(cnf.context)
                    parsed = parse_reply(raw)
                except (ValueError, KeyError) as e:
                    print(f"\n{C_ERR}invalid reply: {e}{C_RST}\n")
                    break

                stats.print(len(cnf.context))
                content = parsed["content"]

                print(f"{C_MDL}model: {C_RST}{parsed['answer']}")
                if content:
                    print(f"{C_RAW}content:\n{content}{C_RST}")

                if parsed["tool"] in ("write", "execute") and content \
                        and content != prev_code and auto_runs <= cnf.max_auto_runs:
                    auto_runs += 1
                    prev_code = content
                    run_report = run_cpp_code(strip_fences(content))
                    print(f"{C_RAW}run {auto_runs}:\n{run_report}{C_RST}\n")

                    cnf.context.append({"role": "assistant", "content": raw})
                    cnf.context.append({
                        "role": "user",
                        "content": f"tool result:\n{run_report}\n"
                                   "Explain the result briefly (max 256 chars).",
                    })
                    continue

                
                cnf.context.append({"role": "assistant", "content": raw})
                break

            print()

    except KeyboardInterrupt:
        print(f"\n{C_MDL}model: {C_RST}interrupted, bye")


if __name__ == "__main__":
    main()
