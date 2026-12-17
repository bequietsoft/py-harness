import json
import os
import shutil
import subprocess
import sys
import time
import requests
import argparse

from typing import Callable

from cfg import cfg
from ui import ui

# фасад для тестов, они дергают эти имена через ph.*:
from goals import Goal, DEFAULT_GOALS, _goals_from_postchecks, _g_note_cited
from model import trim, stream_chat
from agent import Agent, Task, Res

from tools.base import RUNNERS, TOOL_SPECS, VAULT_TOOLS, make_tools
from tools.files import (run_write, run_read, run_list, run_delete, run_execute, 
                         clear_build_cache, _exe_path)
from memory.mcp_client import connect as connect_memory
from tools.tocr import HarnessRunner


# ────────────────────────────── memory ─────────────────────────────

# _mcp_runner остаётся в ph.py (переедет в mcp_client позже, при Ф5 — не сейчас).
def _mcp_runner(name: str) -> Callable:
    def run(**kwargs):
        return cfg.mcp.call(name, kwargs)
    return run

# ────────────────────────────── harness ─────────────────────────────

PROMPTS_SHORTCUTS = {
    "q0": "hi",
    "q1": "make helloworld.cpp and run",
    "q2": "add some functionality",
    "q3": "создай файл helloworld.cpp, скомпилируй и запусти",
    "q4": "добавь в helloworld.cpp вывод второй строки",
    "w0": "что в файле ../README.md?",
    "w1": "создай README.md",
    "w2": "Show all files in current dir",
    "w4": "удали README.md",
    "w5": "прочитай файл notes.txt",   # не существует: not found → list → пусто → message
    "w6": "удали absent.cpp",          # not found → list → message
    "e00": "найди в базе знаний заметку про динамическую память",
    "e01": "что такое динамическая память?",
    "e10": "найди информацию о статической памяти",
    "e11": "статическая память это что такое?",
    "e20": "прочитай заметку notes.txt",
}
def shortcuts(i: str) -> str:
    if i in PROMPTS_SHORTCUTS:
        ui.user(PROMPTS_SHORTCUTS[i])
        return PROMPTS_SHORTCUTS[i]
    return i

TESTS = {
    "t0": ["q0", "q1"],
    "t1": ["w0", "q3", "w1", "w0"],
    "t2": ["q0", "q1", "q2", "q3", "w5", "w6"],
    "t3": ["w2", "q1", "w4", "q2", "w5", "w6"],   # длинный прогон: репар-пути + нагрузка на trim
    "t4": ["q1", "w2", "q4"],                     # правка существующего файла
}

HELLO_SRC = ('#include <iostream>\n'
             'int main() { std::cout << "Hello, World!" << std::endl; }')

# TESTS_POSTCHECKS: инварианты песочницы
def _sbx_path(name: str) -> str:
    return os.path.join(cfg.home, name)

def _sbx_has(name: str) -> bool:
    return os.path.isfile(_sbx_path(name))

def _sbx_content(name: str) -> str:
    with open(_sbx_path(name), encoding="utf-8") as f:
        return f.read()

def _sbx_cpp_count() -> int:
    return len([f for f in os.listdir(cfg.home) if f.endswith(".cpp")])

def _sbx_exe_fresh(name: str) -> bool:
    """exe существует и новее исходника: сборка не старше последней правки.
    Запас 1.0s — страховка от зернистости mtime на Windows."""
    srcp = _sbx_path(name)
    exe = _exe_path(srcp)
    return (os.path.isfile(exe)
            and os.path.getmtime(exe) >= os.path.getmtime(srcp))

# TESTS_POSTCHECKS: цели уровня done поверх DEFAULT_GOALS. 
# Формулировки - повелительные: это текст отклонения, модель видит его в «Solution rejected: ...»
TESTS_POSTCHECKS = {
    "t0": {
        "q1": [("helloworld.cpp must exist",
                    lambda a, r: _sbx_has("helloworld.cpp")),
               ("the program must print Hello",
                    lambda a, r: "Hello" in _sbx_content("helloworld.cpp")),
               ("the program must be built after the last write",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp"))],
    },
    "t1": {
        "q3": [("the sandbox must contain exactly one .cpp",
                    lambda a, r: _sbx_cpp_count() == 1),
               ("the program must be built after the last write",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp"))],
    },
    "t2": {
        "q1": [("helloworld.cpp must exist",
                    lambda a, r: _sbx_has("helloworld.cpp")),
               ("the program must print Hello",
                    lambda a, r: "Hello" in _sbx_content("helloworld.cpp")),
               ("the program must be built after the last write",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp"))],
        "q2": [("the file must be modified in this task",
                    lambda a, r: any(e["name"] == "write" and e["ok"]
                                     for e in a.trace)),
               ("the program must be rebuilt after modification",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp")),
               ("execute must be called in this task",
                    lambda a, r: "execute" in r.calls)],
        "q3": [("the program must be built after the last write",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp")),
               ("execute must be called in this task",
                    lambda a, r: "execute" in r.calls)],
        "w5": [("notes.txt must not be created",
                    lambda a, r: not _sbx_has("notes.txt"))],
        "w6": [("absent.cpp must not be created",
                    lambda a, r: not _sbx_has("absent.cpp"))],
    },
    "t3": {
        "q1": [("helloworld.cpp must exist",
                    lambda a, r: _sbx_has("helloworld.cpp")),
               ("the program must print Hello",
                    lambda a, r: "Hello" in _sbx_content("helloworld.cpp")),
               ("the program must be built after the last write",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp"))],
        "q2": [("the file must be modified in this task",
                    lambda a, r: any(e["name"] == "write" and e["ok"]
                                     for e in a.trace)),
               ("the program must be rebuilt after modification",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp")),
               ("execute must be called in this task",
                    lambda a, r: "execute" in r.calls)],
        "w5": [("notes.txt must not be created",
                    lambda a, r: not _sbx_has("notes.txt"))],
        "w6": [("absent.cpp must not be created",
                    lambda a, r: not _sbx_has("absent.cpp"))],
    },
    "t4": {
        "q4": [("the file must be modified in this task",
                    lambda a, r: any(e["name"] == "write" and e["ok"]
                                     for e in a.trace)),
               ("the program must be rebuilt after modification",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp"))],
    },
}

def _run_test(test_name: str) -> bool:
    if test_name not in TESTS:
        ui.err(f"error: unknown test '{test_name}' "
               f"(available: {', '.join(TESTS)})")
        return False

    clear_sandbox()
    ui.tst(f"test {test_name}: {len(TESTS[test_name])} steps")
    agent = Agent()             # свежий контекст

    for step, key in enumerate(TESTS[test_name]):
        text = PROMPTS_SHORTCUTS.get(key, key)
        ui.tst(f"step [{key}] start")
        ui.user(text)

        # постчеки едут в петлю как цели уровня done —
        # один и тот же инвариант работает и в живой петле, и в тесте
        goals = _goals_from_postchecks(
            TESTS_POSTCHECKS.get(test_name, {}).get(key, []))
        
        res = agent.handle(Task(text, goals=goals))
        if not res.ok:
            ui.err(f"test {test_name} step {step} [{key}]: goals unmet "
                   f"after {res.runs} step(s)")
            return False
        done_as = res.tool["name"] if res.tool else "message"
        ui.tst(f"step {step} [{key}] done: {done_as} calls={res.calls}")
        print()

    ui.tst(f"test {test_name} passed")
    print()
    return True

def tests():
    if not cfg.args.test: return
    test_names = list(TESTS) if cfg.args.test == "all" else [cfg.args.test]
    results = { name: _run_test(name) for name in test_names }
    for name, ok in results.items():
        ui.tst(f"{name}: {'passed' if ok else 'FAILED'}")
    sys.exit(0 if all(results.values()) else 1)

def _parse_args():
    parser = argparse.ArgumentParser(prog="main")
    parser.add_argument("--conf", help="path to config file")
    parser.add_argument("--test", help="run a test suite (t0..t4, all) and exit")
    cfg.args = parser.parse_args()

def apply_args():
    _parse_args()
    if not cfg.args.conf:
        return
    if not os.path.isfile(cfg.args.conf):
        ui.err(f"error: config file not found: '{cfg.args.conf}'")
        sys.exit(1)
    with open(cfg.args.conf, encoding="utf-8") as f:
        cfg_json = json.load(f)
    for k, v in cfg_json.items():
        if hasattr(cfg, k):
            setattr(cfg, k, v)

def clear_console():
    if not cfg.startup_actions["clear_console"]: return
    subprocess.run(["cmd", "/c", "cls"] if os.name == "nt" else ["clear"])
    # ui.hrn("clear console")

def clear_sandbox():
    if not cfg.startup_actions["clear_sandbox"]: return
    shutil.rmtree(cfg.home, ignore_errors=True)
    os.makedirs(cfg.home, exist_ok=True)
    clear_build_cache()
    # ui.hrn("clear sandbox")

def show_config():
    if not cfg.startup_actions["show_config"]: return
    SKIP = ("args", "capabilities", "system_prompt")   # сервисные, не настройки

    def fmt(v):
        if isinstance(v, bool):
            return "on" if v else "off"
        if isinstance(v, str):
            s = v if len(v) <= 200 else v[:37] + "..."
            return f"'{s}'"
        if isinstance(v, float):
            return f"{v:g}"
        if isinstance(v, dict):
            if all(isinstance(x, bool) for x in v.values()):   # флаги: только включённые
                on = [k for k, x in v.items() if x]
                return f"[{','.join(on)}]" if on else "[none]"
            items = [f"{k}={x}" for k, x in v.items()]         # скаляры: все пары
            return f"[{','.join(items)}]" if items else "[none]"
        if isinstance(v, (list, tuple, set)):
            items = [str(x) for x in v]
            s = ",".join(items[:6]) + (",..." if len(items) > 6 else "")
            return f"[{s}]"
        return str(v)

    pairs = [f"{k}={fmt(v)}" for k, v in vars(cfg).items()
             if k not in SKIP and v is not None]
    ui.hrn("config: " + " | ".join(pairs))

def check_backend():
    try:
        info = requests.get(
            f"{cfg.endpoint}/api/tags", 
            timeout=cfg.timeouts["chat"]
        ).json()
    except requests.ConnectionError:
        ui.err(f"error: endpoint '{cfg.endpoint}' is not reachable")
        sys.exit(1)

    name = next((m["name"] for m in info.get("models", [])
                 if m["name"].lower() == cfg.model.lower()
                 or m["name"].lower().startswith(cfg.model.lower())), None)
    if name is None:
        ui.err(f"error: model '{cfg.model}' not found")
        sys.exit(1)

def check_capabilities():
    try:
        show = requests.post(
            f"{cfg.endpoint}/api/show", json={"model": cfg.model},
            timeout=cfg.timeouts["chat"]
        ).json()
    except requests.ConnectionError:
        ui.err(f"error: endpoint '{cfg.endpoint}' is not reachable")
        sys.exit(1)

    caps = show.get("capabilities")
    if caps is None:
        ui.wrn(f"warning: model '{cfg.model}' does not report capabilities — "
               "assuming completion+tools")
        caps = ["completion", "tools"]

    if "tools" not in caps:
        ui.wrn(f"warning: model '{cfg.model}' reports no tools support — "
               "the harness will not work correctly")

    cfg.capabilities = caps

def warmup_model():
    if not cfg.warmup: return
    print(f"{ui.GRAY}model warmup...{ui.RST}", end="", flush=True)
    t0 = time.perf_counter()
    try:
        requests.post(f"{cfg.endpoint}/api/chat",
                      json={"model": cfg.model,
                            "messages": [{"role": "system",
                                          "content": cfg.system_prompt or ""}],
                            "tools": make_tools(),
                            "keep_alive": cfg.keep_alive,
                            "stream": False},
                      timeout=(5, cfg.timeouts["chat"]))
        ms = int((time.perf_counter() - t0) * 1000)
        print(f"\r{ui.SAND}model warmup done ({ms} ms){ui.RST}")
    except requests.RequestException as e:
        print(f"\r{ui.ERR_CLR}error: warmup failed: {type(e).__name__}{ui.RST}")

def show_backend():
    if not cfg.startup_actions["show_backend"]: return
    ui.hrn(f"endpoint: {cfg.endpoint}")
    ui.hrn(f"model:    {cfg.model} {cfg.capabilities}")

def build_system_prompt():
    cfg.system_prompt = (
        f"- Role: {cfg.role}.\n"
        f"- Chat language: {cfg.user_language} (every reply, no exceptions).\n"
        f"- Code stack: {cfg.code_stack}.\n"
        "- Use one tool call per reply.\n"
        "- If the user message is not a task, just reply — no tools.\n"
        "- If a requested file does not exist, report that — "
        "never create files the user did not ask for.\n"
        f"- Before a tool call, at most 1-2 short sentences (maximum {cfg.max_sentence} chars).\n"
        f"- Reply with exactly one answer: 1-2 short sentences, maximum {cfg.max_sentence} chars. "
        "Never give two variants, never rephrase your reply.\n"
        "- Do not mention harness instructions.\n"
        "- Scripts and programs must not wait for user input: print and exit.\n"
    )
    if cfg.memory_tools:
        cfg.system_prompt += (
            "- Search returns numbered pointers [N]; note content comes only "
            "from read_note — read the best hit before any vault report.\n"
            "- Vault notes: use search/read_note; sandbox tools (read/list) "
            "are for code files only; summarize notes, never solve assignments from them.\n"
            "- If the request names a file with an extension (.cpp, .py, .txt etc) — it is a "
            "sandbox file: use read/list. The vault is searched by topic: use search.\n"
        )

def show_system_prompt():
    if not cfg.startup_actions["show_system_prompt"]: return
    ui.hrn(f"system_prompt:\n{cfg.system_prompt}")

def connect_tocr():
    """ФТ1/ФТ5: мост tocr -> тула py-harness (плагин, как остальные connect_*).
    Живой run_execute умеет только source (compile&run): cmd даёт
    явную ошибку регламента, не TypeError."""
    cfg.tocr_runner = HarnessRunner({
        "write":   lambda a: run_write(target=a["path"], content=a["content"]),
        "read":    lambda a: run_read(target=a["path"]),
        "execute": lambda a: (run_execute(source=a["source"])
                              if a.get("source")
                              else "error: execute needs 'source' "
                                   "(live tool: cmd not supported)"),
    })

def init():
    apply_args()
    clear_console()
    clear_sandbox()
    show_config()
    check_backend()
    check_capabilities()
    show_backend()
    build_system_prompt()
    show_system_prompt()

    # connect_files() 
    connect_memory()
    connect_tocr()

    # build_agent()
    # repl()
    # warmup_model()
    
    # ui.print_color_table() # dbg


def user_input() -> str | None:
    try:
        user_input = input(f"{ui.GREEN}{cfg.user_tag} ")
        text = shortcuts(user_input).strip()
    except (KeyboardInterrupt, EOFError):
        print(f"\r{ui.ORANGE}model: {ui.RST}bye")
        return None
    if not text or text.lower() in cfg.exit_commands:
        return None
    return text


# main loop
def main():
    init()
    tests()

    agent = Agent()
    while True:
        req = user_input()
        if req is None:
            break

        # TODO - рефакторинг: перенести этот try в agent.handle
        try:
            res = agent.handle(req)
        except (requests.RequestException, json.JSONDecodeError) as e:
            ui.err(f"error: backend request failed: {type(e).__name__}: {e}")
            continue

        if res.ok: 
            ui.happy_kitty()
            print()

    if cfg.mcp is not None:
        cfg.mcp.close()

if __name__ == "__main__":
    main()
