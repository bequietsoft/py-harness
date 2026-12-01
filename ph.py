import subprocess
import tempfile
import os
import sys
import argparse
import requests
import json
import time

DIM    = "\033[90m"        # тёмно-серый
ORANGE = "\033[38;5;208m"  # оранжевый из 256-палитры
RESET  = "\033[0m"

MODEL         = "lfm3:1.7b"
BASE_URL_PORT = "http://localhost:11434"
MAX_HISTORY   = 20

SCHEMA = {
    "type": "object",
    "properties": {
        "answer":    {"type": "string",  "description": "Explanation for the student"},
        "code":      {"type": "string",  "description": "C++ code snippet, empty string if none"},
        "needs_run": {"type": "boolean", "description": "True if the code should be compiled and executed"},
    },
    "required": ["answer", "needs_run"],
}

def parse_args():
    p = argparse.ArgumentParser(prog="py-harness")
    p.add_argument("--model", default=MODEL, help="ollama model name")
    p.add_argument("--conf", help="path to config file [UNDER CONSTRUCTION]")
    p.add_argument("--goal", help="session goal for the tutor [UNDER CONSTRUCTION]")
    return p.parse_args()

def ensure_model():
    try:
        r = requests.get(f"{BASE_URL_PORT}/api/tags", timeout=5)
        r.raise_for_status()
        installed = [m["name"] for m in r.json()["models"]]
        if MODEL not in installed:
            print(f"model {MODEL} not found, downloading...")
            with requests.post(f"{BASE_URL_PORT}/api/pull", json={"name": MODEL}, stream=True) as pull:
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
    caps = requests.post(f"{BASE_URL_PORT}/api/show", json={"name": MODEL}).json()
    print(f"{ORANGE}{BASE_URL_PORT}/{MODEL} {DIM}{caps.get('capabilities')}{RESET}\n")
    return "tools" in caps.get("capabilities", [])

def trim_history(history):
    if len(history) <= MAX_HISTORY:
        return history
    return [history[0]] + history[-(MAX_HISTORY - 1):]

def make_payload(history):
    return {
        "model": MODEL,
        "messages": trim_history(history),
        "stream": True,
        "format": SCHEMA, # structured output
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
            parts.append(f"gen: {gen_n} tok за {gen_s:.2f}s = {gen_n / gen_s:.1f} tok/s")
        if self.live_rate is not None:
            parts.append(f"live: {self.live_rate:.1f} tok/s")
        if pr_n and pr_s:
            parts.append(f"prompt: {pr_n} tok за {pr_s:.2f}s = {pr_n / pr_s:.1f} tok/s")
        if parts:
            print(f"{DIM}{' | '.join(parts)}{RESET}")

        print(f"{DIM}context size: {context_size}, wall time: {self.total:.2f}s{RESET}")

def stream_chat(history):
    """
    Отправить запрос и напечатать ответ по мере генерации.
    Возвращает (полный_ответ, stats).
    """

    stats = Stats()
    reply = ""
    with requests.post(
        f"{BASE_URL_PORT}/api/chat", 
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
    """Проверить структуру ответа модели. Возвращает словарь или raises."""
    reply = json.loads(raw) # невалидный JSON -> ValueError наружу
    if not isinstance(reply, dict):
        raise ValueError("reply is not an object")
    if not isinstance(reply.get("answer"), str):
        raise ValueError("field 'answer' must be a string")
    if not isinstance(reply.get("needs_run"), bool):
        raise ValueError("field 'needs_run' must be boolean")
    reply.setdefault("code", "")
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


def main():
    global MODEL
    args = parse_args()
    MODEL = args.model

    if not ensure_model() or not check_capabilities(): 
        sys.exit(1)

    history = [{
        "role": "system", 
        "content": "You are best and fastest coding agent. \
        Always answer in the given JSON schema."
    }]
    auto_runs = 0

    try:
        while True:
            try:
                user_input = input(f"{ORANGE}user:{RESET} ").strip()
            except (KeyboardInterrupt, EOFError):   # Ctrl+C / Ctrl+D
                print(f"\r{ORANGE}model: {RESET}bye")
                break

            if not user_input or user_input.lower() in ("exit", "quit", "bye"):
                break

            history.append({"role": "user", "content": user_input})
            auto_runs = 0

            while True: # модель → инструмент → модель
                print(f"{DIM}model(raw): ", end="")
                try:
                    raw, stats = stream_chat(history)
                    parsed = parse_reply(raw)
                except (ValueError, KeyError) as e:
                    print(f"\n{DIM}invalid reply: {e}{RESET}\n")
                    history.pop()
                    break

                print()
                stats.print(len(history))
                print(f"{ORANGE}model:{RESET} {parsed['answer']}")
                if parsed["code"]:
                    print(f"{DIM}code:\n{parsed['code']}{RESET}")

                if parsed["needs_run"] and parsed["code"] and auto_runs < 2:
                    auto_runs += 1
                    report = run_cpp_code(parsed["code"])
                    print(f"{DIM}--- run ---\n{report}--- end ---{RESET}")
                    history.append({"role": "assistant", "content": raw})
                    history.append({"role": "user",
                                    "content": f"tool result:\n{report}\nExplain the result briefly."})
                    continue # модель сразу комментирует отчёт

                history.append({"role": "assistant", "content": raw})
                break # ход завершён — ждём пользователя

            print()

    except KeyboardInterrupt: # Ctrl+C
        print(f"\n{ORANGE}model: {RESET}interrupted, bye")


if __name__ == "__main__":
    main()
