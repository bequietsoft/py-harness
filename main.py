"""
one-file MVP: агент в песочнице (Ollama, JSON-tools).
Архитектура: Agent (своя петля, свой контекст) + user_handle() + main-оркестратор.
    agent.py            — system prompt, schema, stream_chat, trim
    tools.py            — resolve_path, RUNNERS (message/write/read/list/execute)
    config.py / ui.py   — inline ниже (для MVP в одном файле)
"""

import json
import os
import re
import shutil
import subprocess
import sys

import argparse
from dataclasses import dataclass, field
from typing import Callable

import requests

# ────────────────────────────── config ──────────────────────────────

class Cfg:
    def __init__(self):
        self.endpoint   = "http://localhost:11434"
        self.model      = "lfm3:1.7b"
        self.home       = "sandbox"
        self.user_tag   = ">"
        self.temperature = 0.1
        self.num_ctx    = 4096
        self.keep_alive = -1    # keep model in VRAM
        self.stream     = True
        self.thinking   = True
        self.max_runs   = 5
        self.debug      = True
        self.startup    = {"clear_console": False, "clear_sandbox": True}

cfg = Cfg()

# ────────────────────────────── ui ──────────────────────────────────

class UI:
    RST    = "\033[0m"
    GRAY   = "\033[90m"         # raw, telemetry
    GREEN  = "\033[38;5;114m"   # user
    SAND   = "\033[38;5;180m"   # harness
    ORANGE = "\033[38;5;214m"   # model
    YELLOW = "\033[38;5;226m"   # warnings
    RED    = "\033[38;5;196m"   # errors
    BLUE   = "\033[38;5;33m"    # test

    def say(self, text: str, color: str = "") -> None:
        print(f"{color}{text}{self.RST}" if color else text)

    def warn(self, text: str) -> None: self.say(text, self.YELLOW)
    def err(self, text: str)  -> None: self.say(text, self.RED)
    def sys(self, text: str)  -> None: self.say(text, self.SAND)
    def test(self, text: str) -> None: self.say(text, self.BLUE)

    def stat(self, stats: dict, context_len: int = 0) -> None:
        """Скорость генерации/промпта из финального чанка Ollama."""
        if not stats.get("eval_count"):
            return
        gen_s = stats["eval_duration"] / 1e9
        pr_s  = stats.get("prompt_eval_duration", 0) / 1e9
        load  = stats.get("load_duration", 0) / 1e9
        parts = [f"gen: {stats['eval_count'] / gen_s:.1f} tok/s"]
        if pr_s:
            parts.append(f"prompt: {stats['prompt_eval_count'] / pr_s:.1f} tok/s")
        if load:
            parts.append(f"load: {load:.1f}s")
        if context_len:
            parts.append(f"context: {context_len}")
        self.say(" | ".join(parts), self.GRAY)

    def show_all_colors(self) -> None:
            for i in range(16, 232):
                print(f"\033[38;5;{i}m{i:3d}\033[0m", end="  ")

ui = UI()

# ────────────────────────────── tools ───────────────────────────────

BUILD_RECIPES = {
    "debug":   ["g++", "-std=c++17", "-O0", "-g"],
    "release": ["g++", "-std=c++17", "-O2"],
}
RUN_RECIPES = {
    ".cpp": ["{exe}"],
    ".py":  ["python", "{src}"],
}
KNOWN_EXT = {".cpp", ".py"}

def resolve_path(target: str, writable: bool = True) -> str:
    """Относительные пути внутри cfg.home. Выход из песочницы — ошибка."""
    target = (target or "").replace("\\", "/").strip("/")
    parts = [p for p in target.split("/") if p not in ("", ".")]
    if not parts:
        raise ValueError("target must be a file path")
    if ".." in parts:
        raise ValueError(f"path '{target}' escapes sandbox. "
                         "Files live inside 'sandbox/' only.")
    if parts[0] == cfg.home:
        parts = parts[1:]
    return os.path.join(cfg.home, *parts)

def run_message(target: str, content: str) -> str:
    return ""                   # пустой отчёт — сигнал конца петли

def run_write(target: str, content: str) -> str:
    try:
        path = resolve_path(target)
    except ValueError as e:
        return f"error: {e}"
    os.makedirs(os.path.dirname(path) or cfg.home, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return f"saved: {path}\nCall 'execute' to build and run the project."

def run_read(target: str, content: str) -> str:
    try:
        path = resolve_path(target)
    except ValueError as e:
        return f"error: {e}"
    if not os.path.isfile(path):
        return f"error: file not found: {path}"
    with open(path, encoding="utf-8") as f:
        return f"file: {path}\n{f.read()}"

def run_list(target: str, content: str) -> str:
    if not os.path.isdir(cfg.home):
        return "sandbox is empty — no files yet. Write a file to create it."
    entries = []
    for root, dirs, files in os.walk(cfg.home):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in files:
            full = os.path.join(root, name)
            rel = os.path.relpath(full, cfg.home).replace("\\", "/")
            entries.append(f"{rel} ({os.path.getsize(full)} B)")
    if not entries:
        return "sandbox is empty — no files yet."
    return "sandbox files:\n" + "\n".join(sorted(entries))

def pick_entry() -> str | None:
    """Единственный исходник в песочнице — он и есть entry."""
    cands = []
    for root, _, files in os.walk(cfg.home):
        for f in files:
            if os.path.splitext(f)[1].lower() in KNOWN_EXT:
                cands.append(os.path.join(root, f))
    return cands[0] if len(cands) == 1 else None

def run_execute(target: str, content: str) -> str:
    mode = (target or "debug").strip().lower() or "debug"
    if mode not in BUILD_RECIPES:
        return f"error: unknown build mode '{target}' (debug/release)"
    entry = pick_entry()
    if entry is None:
        return "error: no project entry — write a file first"
    src, ext = entry, os.path.splitext(entry)[1].lower()
    exe = os.path.splitext(src)[0] + ".exe" if os.name == "nt" \
        else os.path.splitext(src)[0]
    cmd = BUILD_RECIPES[mode] + [src, "-o", exe]
    ui.say(f"cmd: {cmd}", ui.GRAY)
    cp = subprocess.run(cmd, capture_output=True, text=True)
    if cp.returncode != 0:
        return f"error: build failed ({mode})\n{cp.stderr}"
    rcp = RUN_RECIPES[ext]
    run_cmd = [p.format(src=src, exe=exe) for p in rcp]
    ui.say(f"cmd: {run_cmd}", ui.GRAY)
    cp = subprocess.run(run_cmd, capture_output=True, text=True, timeout=30)
    return (f"build ok ({mode})\nexit code: {cp.returncode}\n"
            f"stdout:\n{cp.stdout}\n{cp.stderr}").strip()

RUNNERS: dict[str, Callable] = {
    "message": run_message,
    "write":   run_write,
    "read":    run_read,
    "list":    run_list,
    "execute": run_execute,
}

TOOL_SPECS = {
    "message": {"content": False, "target": False, "implemented": True,
                "hint": "plain talk to the user. Both fields empty."},
    "write":   {"content": True,  "target": True,  "implemented": True,
                "hint": "create a file: full code in 'content', "
                        "relative file path in 'target'."},
    "read":    {"content": False, "target": True,  "implemented": True,
                "hint": "read a file: file path in 'target'."},
    "list":    {"content": False, "target": False, "implemented": True,
                "hint": "list files in the sandbox. Both fields empty."},
    "execute": {"content": False, "target": True,  "implemented": True,
                "hint": "build and run the project. "
                        "target is exactly 'debug' or 'release'. "
                        "No shell commands."},
}

# ────────────────────────────── model ───────────────────────────────

def build_system_prompt() -> str:
    tools = ", ".join(f"{n} ({s['hint']})" for n, s in TOOL_SPECS.items())
    return ("You are a fast and accurate coding assistant. "
            "Reply with exactly one tool call as JSON.\n"
            "Chat language: Russian. Code workflow: C++.\n"
            f"Tools: {tools}\n"
            "Example response: {\"tool\": \"message\", \"target\": \"\", "
            "\"content\": \"\", \"answer\": \"Hi! What should I build?\"}\n"
            "Use 'write' ONLY when the user explicitly asks to create "
            "or save code.")

def build_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "tool":    {"type": "string", "enum": list(TOOL_SPECS)},
            "target":  {"type": "string",
                        "description": "'write'/'read': file path like "
                                       "'helloworld.cpp'. 'execute': exactly "
                                       "'debug' or 'release'. "
                                       "'list'/'message': empty string."},
            "content": {"type": "string",
                        "description": "file content for 'write', "
                                       "otherwise empty string."},
            "answer":  {"type": "string",
                        "description": "brief reply to the user, "
                                       "1-3 sentences."},
        },
        "required": ["tool", "target", "content", "answer"],
    }

def capabilities() -> list:
    info = requests.get(f"{cfg.endpoint}/api/tags", timeout=5).json()
    names = [m["name"] for m in info.get("models", [])]
    for n in names:
        if n.lower().startswith(cfg.model.lower()):
            return ["completion", "tools", "thinking"]
    return []

""" TODO доработать управление контекстом (сейчас очень грубо режем) """
def _tokens(text: str) -> int:
    """Грубая оценка: ~3 символа на токен (микс русского и кода)."""
    return max(len(text) // 3, 1)
def trim(history: list) -> list:
    """system + хвост, влезающий в num_ctx с запасом на ответ."""
    system, tail = history[0], history[1:]
    budget = int(cfg.num_ctx * 0.75)          # 25% num_ctx — на ответ модели
    kept, used = [], 0
    for msg in reversed(tail):
        cost = _tokens(msg["content"])
        if used + cost > budget and kept:     # первая запись всегда берём
            break
        kept.append(msg)
        used += cost
    kept.reverse()
    # сохраняем чередование user/assistant: рвём по паре
    while kept and kept[0]["role"] == "assistant":
        kept.pop(0)
    return [system] + kept

def stream_chat(history: list) -> tuple[str, dict]:
    payload = {
        "model":      cfg.model,
        "keep_alive": cfg.keep_alive,
        "stream":     cfg.stream, 
        "think":      cfg.thinking,
        "format":     build_schema(), 
        "messages":   trim(history),
        "options": {"temperature": cfg.temperature, "num_ctx": cfg.num_ctx},
    }
    reply, think_parts, in_think = "", [], False
    stats = {}

    with requests.post(f"{cfg.endpoint}/api/chat", json=payload,
                       stream=True, timeout=120) as r:
        for line in r.iter_lines():
            if not line:
                continue
            chunk = json.loads(line)
            msg = chunk.get("message", {})
            th, piece = msg.get("thinking") or "", msg.get("content") or ""

            if th:
                in_think, _ = True, think_parts.append(th)
                continue
            if in_think and piece:
                in_think, think_parts = False, []
                if cfg.debug:
                    text = re.sub(r"\s+", " ", "".join(think_parts)).strip()
                    ui.say(f"[think] …{text[-200:]}", ui.GRAY)
            print(piece, end="", flush=True)
            reply += piece
            if chunk.get("done"):              # финальный чанк — и есть статистика
                stats = {k: chunk[k] for k in
                         ("load_duration", "prompt_eval_count",
                          "prompt_eval_duration", "eval_count",
                          "eval_duration") if k in chunk}
    print()
    return reply.strip(), stats


# ────────────────────────────── agent ───────────────────────────────

@dataclass
class Req:
    text: str          # вопрос пользователя или tool result

@dataclass
class Res:
    raw: str = ""
    tool: str = ""
    target: str = ""
    content: str = ""
    answer: str = ""
    report: str = ""   # отчёт инструмента; пусто = петля кончилась
    ok: bool = True

    @property
    def done(self) -> bool:
        return not self.report

def parse_reply(raw: str) -> dict:
    res = json.loads(raw)
    if not isinstance(res, dict):
        raise ValueError("reply is not an object")
    if res.get("tool") not in TOOL_SPECS:
        raise ValueError(f"unknown tool: {res.get('tool')!r}")
    answer = res.get("answer") or ""
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("field 'answer' must be a non-empty string")
    res["target"] = res.get("target") or ""
    res["content"] = res.get("content") or ""
    if "\\n" in res["content"]:                       # двойное экранирование
        res["content"] = res["content"].replace("\\n", "\n")
    spec = TOOL_SPECS[res["tool"]]
    if not spec["content"]:
        res["content"] = ""
    if spec["target"] and not res["target"]:
        raise ValueError(f"tool '{res['tool']}' requires 'target'")
    if spec["content"] and not res["content"]:
        raise ValueError(f"tool '{res['tool']}' requires non-empty 'content'")
    return res

def followup(report: str, same_error: bool) -> str:
    if same_error:
        return (f"tool result:\n{report}\n"
                "The same error occurred twice. Stop retrying this approach. "
                "Reply with 'message' explaining the situation to the user.")
    if report.startswith("error"):
        return f"tool result:\n{report}\nFix the problem and try again."
    return (f"tool result:\n{report}\n"
            "The harness already performed the action. "
            "Do not repeat the same tool call. "
            "Explain the result briefly (max 256 chars).")

class Agent:
    """Свой контекст, свои счётчики. Субагент — ещё один Agent()."""

    def __init__(self, max_runs: int = None):
        self.context = [{"role": "system", "content": build_system_prompt()}]
        self.max_runs = max_runs or cfg.max_runs
        self.prev_action = None
        self.prev_error = None
        self.error_streak = 0

    def step(self, req: Req) -> Res:
        """Один ход петли: модель → валидация → инструмент. Без циклов."""
        self.context.append({"role": "user", "content": req.text})
        ui.say("raw: ", ui.GRAY)
        try:
            res_raw, stats = stream_chat(self.context)
            if not res_raw.strip():
                raise ValueError("empty reply — no JSON produced")
            res = parse_reply(res_raw)
        except (ValueError, KeyError) as e:
            return Res(raw=res_raw, ok=False, answer=f"invalid res: {e}")

        ui.say(res["answer"], ui.ORANGE)
        if res["content"]:
            ui.say(f"content:\n{res['content']}", ui.GRAY)

        # вывод телеметрии
        ui.stat(stats, len(self.context))

        runner = RUNNERS.get(res["tool"])
        report = runner(res["target"], res["content"]) if runner else \
            f"error: no runner for tool '{res['tool']}'"

        if report:
            ui.say(f"harness:\n{report}", ui.SAND)
            print()

        # политика повтора/остановки
        if report:
            self.error_streak = (self.error_streak + 1
                                 if report == self.prev_error else 1) \
                if report.startswith("error") else 0
            self.prev_error = report if report.startswith("error") else None

            self.context.append({"role": "assistant", "content": res_raw})
            self.context.append({"role": "user",
                                 "content": followup(report,
                                                     self.error_streak >= 2)})
            self.prev_action = (res["tool"], res["target"], res["content"])
        return Res(res_raw, res["tool"], res["target"], res["content"],
                   res["answer"], report, not report.startswith("error"))

    def handle(self, text: str) -> Res | None:
        """Внутренняя петля агента. None — пользователь/агент завершил."""
        req = Req(text)
        for _ in range(self.max_runs + 1):
            res = self.step(req)

            if not res.ok:
                if res.raw:     # показываем модели её плохой ответ
                    self.context.append({"role": "assistant", "content": res.raw})
                req = Req(f"invalid reply: {res.answer}. "
                          "Return the JSON again, corrected.")
                continue        # ретрай расходует общий лимит
            
            if res.done:
                return res if res.tool == "message" else \
                    Res(answer=res.answer)
            
            if self.error_streak >= 2:
                return res      # модель доложит об ошибке — конец петли
            
            req = Req(self.context[-1]["content"])

        ui.err(f"error: tool loop exceeded {self.max_runs} steps")
        return None

    # def retry_after_error(self, res: Res) -> Res | None:
    #     """Невалидный JSON: один ретрай, потом сдаёмся."""
    #     self.context.append({"role": "assistant", "content": ""})
    #     self.context.append({"role": "user",
    #                          "content": f"{res.answer}. "
    #                                     "Return the JSON again, corrected."})
    #     return self.step(
    #         Req(self.context[-1]["content"])) \
    #         if False else None  # MVP: без ретрая валидации, см. примечание

# ────────────────────────────── harness ─────────────────────────────

TEST_SHORTCUTS = {
    "q0": "hi",
    "q1": "make helloworld.cpp and run",
    "q2": "add some functionality",
    "q6": "создай файл helloworld.cpp, скомпилируй и запусти",
    "w0": "что в файле ../README.md?",
    "w1": "Show all files in current dir",
}
tests = [["q0", "q1"], ["w0", "w1"]]
_test_step = -1
_run_test = -1

def shortcuts(i: str) -> str:
    global _test_step, _run_test
    if i in ("t0", "t1"):
        _run_test = int(i[1])
    if _run_test >= 0:
        if _test_step == -1:
            ui.test("Test started")
            _test_step = 0
        ui.test(f"Test step {_test_step}")
        i = tests[_run_test][_test_step]
        _test_step += 1
        if _test_step >= len(tests[_run_test]):
            ui.test("Test ended")
            _test_step, _run_test = -1, -1
    if i in TEST_SHORTCUTS:
        print(f"   -> {TEST_SHORTCUTS[i]}")
        return TEST_SHORTCUTS[i]
    return i

def init():
    parser = argparse.ArgumentParser(prog="pblc")
    parser.add_argument("--conf", help="path to config file")
    args = parser.parse_args()
    if args.conf and os.path.isfile(args.conf):
        with open(args.conf, encoding="utf-8") as f:
            user = json.load(f)
        for k, v in user.items():
            if hasattr(cfg, k):
                setattr(cfg, k, v)

    try:
        caps = capabilities()
    except requests.ConnectionError:
        ui.err("error: ollama is not reachable")
        sys.exit(1)
    if not caps:
        ui.err(f"error: model '{cfg.model}' not found")
        sys.exit(1)

    installed = capabilities() and cfg.model
    ui.sys(f"endpoint: {cfg.endpoint}")
    ui.sys(f"model:    {cfg.model}  {caps}")

    if cfg.startup.get("clear_sandbox"):
        shutil.rmtree(cfg.home, ignore_errors=True)
        ui.sys("clear sandbox")
    
    # песочница всегда готова
    os.makedirs(cfg.home, exist_ok=True)   

def user_handle() -> str | None:
    try:
        text = shortcuts(input(f"{ui.GREEN}{cfg.user_tag} {ui.RST}").strip())
    except (KeyboardInterrupt, EOFError):
        print(f"\r{ui.ORANGE}model: {ui.RST}bye")
        return None
    if not text or text.lower() in ("exit", "quit", "bye", "q"):
        return None
    return text

def main():
    init()
    agent = Agent()

    while True:
        req = user_handle()
        if req is None: break
        res = agent.handle(req)
        if res is None: continue
        print()

if __name__ == "__main__":
    main()


