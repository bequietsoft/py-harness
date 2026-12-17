import json
import os
import shutil
import subprocess
import sys
import time
# import re
# import hashlib
import requests
import argparse

from dataclasses import dataclass, field
from typing import Callable

from cfg import cfg
from ui import ui

# фасад для тестов: они дергают эти имена через ph.*
from goals import Goal, DEFAULT_GOALS, _goals_from_postchecks, _g_note_cited
from tools.base import RUNNERS, TOOL_SPECS, VAULT_TOOLS, make_tools
from tools.files import (run_write, run_read, run_list, run_delete, run_execute, 
                         clear_build_cache, _exe_path)
from memory.mcp_client import connect as connect_memory
from tocr_harness import HarnessRunner

# ────────────────────────────── model ───────────────────────────────

_LAST_PROMPT = 0        # факт: prompt_eval_count последнего живого вызова

def trim(history: list, real_used: int = 0) -> list:
    """Обрезка по факту. Оценок токенов нет: и триггер, и масштаб —
    реальный prompt_eval_count прошлого вызова. Перелив бюджета →
    оставляем пропорциональный свежий хвост истории; границу реза
    сдвигаем, чтобы не оторвать tool-результат от его вызова."""
    budget = int(cfg.num_ctx * cfg.ctx_budget)
    if not real_used or real_used <= budget:
        return history
    system, tail = history[0], history[1:]
    keep = max(int(len(tail) * budget / real_used), 2)
    while keep < len(tail) and tail[len(tail) - keep]["role"] == "tool":
        keep += 1                       # граница не рвёт пару call/result
    kept = tail[len(tail) - keep:]
    ui.hrn(f"context trimmed: {len(tail)} -> {len(kept)} msgs "
           f"(real {real_used}/{budget} tok)")
    return [system] + kept

def _build_payload(messages: list, tools: list | None) -> dict:
    """Payload запроса. Оценки больше нет — она была нужна только дрейф-чеку."""
    payload = {
        "model":      cfg.model,
        "keep_alive": cfg.keep_alive,
        "think":      cfg.thinking,
        "messages":   messages,
        "stream":     True,
        "options": {"temperature": cfg.temperature, 
                    "num_ctx": cfg.num_ctx,
                    "repeat_penalty": cfg.repeat_penalty},
    }
    if tools:
        payload["tools"] = tools
    return payload

def _normal(calls):
    res = []
    for i, tc in enumerate(calls):
        fn = tc.get("function", {})
        args = fn.get("arguments") or {}
        if not isinstance(args, dict):      # страховка: ollama отдаёт dict,
            args = json.loads(args)         # openai-совместимый слой — строку
        res.append({"id": tc.get("id") or f"c{i}",
                        "name": fn.get("name", ""),
                        "args": args})
    return res

STAT_KEYS = ("load_duration", "prompt_eval_count", "prompt_eval_duration",
             "eval_count", "eval_duration")

def _stream_read(payload: dict) -> dict:
    """Один запрос со стримом: печатает thinking/content на лету,
    собирает content, calls, stats. Сериализация — одна: тело и в запрос,
    и в body_bytes."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ui.rst()                                    # сброс цвета перед стримом
    content, calls, stats, in_think = "", [], {}, False
    with requests.post(f"{cfg.endpoint}/api/chat", data=body,
                       headers={"Content-Type": "application/json"},
                       stream=True, timeout=(5, cfg.timeouts["chat"])) as r:
        for line in r.iter_lines():
            if not line:
                continue
            chunk = json.loads(line)
            msg = chunk.get("message", {})
            th = msg.get("thinking") or ""
            if th:
                if cfg.debug_show["thinking"]:
                    print(f"\033[90m{th}\033[0m", end="", flush=True)
                in_think = True
            piece = msg.get("content") or ""
            if piece and in_think:              # граница think → ответ
                if cfg.debug_show["thinking"]:
                    print(f"\n{ui.RST}", end="", flush=True)
                in_think = False
            if piece:
                print(piece, end="", flush=True)
                content += piece
            if msg.get("tool_calls"):
                calls.extend(msg["tool_calls"])
            if chunk.get("done"):
                stats = {k: chunk[k] for k in STAT_KEYS if k in chunk}
    print()
    stats["body_bytes"] = len(body)
    return {"content": content, "calls": _normal(calls), "stats": stats}

def stream_chat(history: list, tools: list | None = None) -> dict:
    global _LAST_PROMPT                          # до первого обращения
    messages = trim(history, _LAST_PROMPT)
    payload = _build_payload(messages, tools)
    out = _stream_read(payload)
    if out["stats"].get("prompt_eval_count"):
        _LAST_PROMPT = out["stats"]["prompt_eval_count"]    # факт на следующий шаг
    return out



# ────────────────────────────── task ──────────────────────────────


@dataclass
class Task:
    """Задача = текст + цели, которые идут с ней в комплекте."""
    text: str
    goals: list | None = None   # None → DEFAULT_GOALS
    budget: int | None = None


# ────────────────────────────── agent ───────────────────────────────


@dataclass
class Res:
    tool: dict | None = None # {"id": ..., "name": ..., "args": ...} — весь вызов
    calls: list[str] = field(default_factory=list)  # тулы текущей задачи
    raw: dict = field(default_factory=dict)
    content: str = ""
    tool_report: str = ""
    done: bool = False       # done=True финальный доклад, [tool is None]
    ok:   bool = True        # цели задачи выполнены в пределах бюджета
    runs: int = 0            # сколько ходов потратила петля

class Agent:
    def __init__(self, max_runs: int | None = None, chat: Callable | None = None):
        self.chat      = chat or stream_chat
        self.context   = [{"role": "system", "content": cfg.system_prompt or ""}]
        self.tools     = make_tools()
        self.max_runs  = max_runs or cfg.max_runs
        self._pending: dict | None = None
        self.trace:    list[dict] = []      # шаги текущей задачи: name/ok/target/error
        self.goals:    list = DEFAULT_GOALS

    def _step(self, pending: dict | None, calls: list[str]) -> Res:
        if pending:
            self.context.append(pending)

        start_time = time.perf_counter()
        # out = {"content": ..., "calls": ..., "stats": ...}
        out = self.chat(self.context, self.tools)
        t_gen = time.perf_counter() - start_time

        msg = {"role": "assistant", "content": out["content"] or ""}
        if out["calls"]:
            msg["tool_calls"] = [
                {
                    "id": c["id"],
                    "type": "function",
                    "function": {"name": c["name"],"arguments": c["args"]}
                }
                for c in out["calls"]]
        self.context.append(msg)

        # ветка message:

        if not out["calls"]:
            # финальный доклад — тул не нужен
            self.trace.append({"name": "message", "ok": True,
                               "target": "", "error": ""})
            ui.stat(out["stats"], len(self.context), t_gen=t_gen)
            return Res(
                done=True, content=out["content"], calls=calls, raw=out
            )

        # ветка tool:

        last_tool_call = out["calls"][0]
        calls.append(last_tool_call["name"])

        if len(out["calls"]) > 1:
            ui.wrn(f"note: {len(out['calls'])} tool calls; taking first")

        if cfg.debug_show["response_raw"]:
            ui.raw(f"raw: {last_tool_call['name']} "
                   f"{json.dumps(last_tool_call['args'], ensure_ascii=False)}")

        fn = RUNNERS.get(last_tool_call["name"])

        # модель может прислать 'answer' — снимаем до диспетчеризации
        args = {k: v for k, v in last_tool_call["args"].items() if k != "answer"}

        t1 = time.perf_counter()
        try:
            tool_report = fn(**args) if fn else \
                f"error: no runner for tool '{last_tool_call['name']}'"
        except TypeError as e:
            # TODO bug - из try оставить только fn(**args) без ловли TypeError
            tool_report = f"error: bad arguments for '{last_tool_call['name']}': {e}"
        t_tool = time.perf_counter() - t1

        ok = not tool_report.lower().startswith("error")

        entry = {
            "name":   last_tool_call["name"], 
            "target": last_tool_call["args"].get("target") 
                or last_tool_call["args"].get("source", ""), 
                # TODO — target, а если его нет (read/write с target, execute с source), fallback на source.
                # плохо - разделить на разные своства ?

            "error":  "" if ok else tool_report.splitlines()[0],
            "ok":     ok,
        }
        if last_tool_call["name"] in VAULT_TOOLS:
            entry["result"] = tool_report
        self.trace.append(entry)

        ui.stat(out["stats"], len(self.context), t_gen=t_gen, t_tool=t_tool)

        
        if ok:
            if last_tool_call["name"] in VAULT_TOOLS:
                ui.mem(tool_report)          # успешный отчёт vault-тула — цвет memory
            else:
                ui.tool_report(last_tool_call["name"], tool_report)
        else:
            ui.err(tool_report)              # любая ошибка — цвет ошибки, без исключений


        return Res(
            done=False, content=out["content"], calls=calls, raw=out,
            tool=last_tool_call, tool_report=tool_report,
        )

    def _finish(self, res: Res, ok: bool) -> Res:
        if res.tool is not None: # закрываем висящий tool_call перед выходом
            self.context.append(self._tool_msg(res))
            self.context = self._sweep(self.context) 
        res.ok = ok
        if ok:
            if cfg.debug_show["done"]: ui.hrn("task: done")
        else:
            ui.err(f"error: goals unmet after {res.runs} step(s)")
        return res

    def handle(self, task: Task | str, budget: int | None = None) -> Res:
        if isinstance(task, str):
            task = Task(task)
        self.goals = task.goals or DEFAULT_GOALS
        self.trace = [] # каждая задача с чистой трассы
        self.context.append({"role": "user", "content": task.text})
        self._pending = None
        calls: list[str] = []
        budget = budget or task.budget or self.max_runs

        for run in range(budget + 1): # потолок вызовов модели: budget+1
            res = self._step(self._pending, calls)
            res.runs = run + 1
            self._pending = None

            if run == budget:
                res.done = True # потолок: done-цели обязаны отработать

            # бюджет = успешные вызовы тулов: бюджетный успех завершает
            # решение: цели 'done' проверяются на нём же, без нового хода
            solved = sum(1 for e in self.trace
                         if e["ok"] and e["name"] != "message")
            if res.tool and self.trace[-1]["ok"] and solved >= budget:
                res.done = True

            fails = []
            for g in self.goals:
                if g.at == "done" and not res.done:
                    continue
                try:
                    msg = g.check(self, res)
                except Exception as e:
                    msg = f"goal check error: {type(e).__name__}: {e}"
                if msg:
                    fails.append(msg if msg == g.describe # дедупликация репромпта
                                 else f"{g.describe} — {msg}")

            if not fails:
                if res.done:
                    return self._finish(res, ok=True)
                if run < budget:
                    self._pending = self._tool_msg(
                        res, "Reply with a short report to the user now.")
                    continue
                raise RuntimeError(          # недостижимо: не-done без fails
                    "task loop: no done, no fails on ceiling")

            if run < budget:
                self._pending = self._tool_msg(
                    res, "Solution rejected: " + "; ".join(fails)
                         + ". Search for another way — one tool call per reply.")
                continue
            return self._finish(res, ok=False)      # бюджет исчерпан

        raise RuntimeError("task loop: ceiling without finish")  # недостижимо


    @staticmethod
    def _tool_msg(res: Res, instruction: str = None) -> dict:
        content = res.tool_report
        if instruction:
            content = f"harness: {instruction}"
            if res.tool_report:
                content = f"{res.tool_report}\n" + content
        if res.tool is None: # репромпт после done/наррации — шлём как user
            return {"role": "user", "content": content}
        return {"role": "tool",
                "tool_call_id": res.tool["id"],
                "content": content}
    
    def _sweep(self, history: list) -> list:
        """После завершения задачи крупные tool-отчёты сжимаются в заглушку:
        содержание уже переработано в доклад модели. id и role сохраняются —
        формат пары call/result не ломается. Последний ход не трогаем."""
        for i, m in enumerate(history[1:-1]):
            s = len(m.get("content", ""))
            if m.get("role") == "tool" and s > cfg.tool_sweep_limit:
                ui.hrn(f"harness: sweep {s} bytes")
                head = m["content"].strip().splitlines()[0][:80]
                history[i + 1] = dict(m, content=f"[{head} … output removed — "
                                                "covered by your report above]")
        return history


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

# Формулировки постчеков — повелительные: они теперь текст отклонения
# описание — это то, что модель увидит в «Solution rejected: …». «execute was called»
# TESTS_POSTCHECKS: цели уровня done поверх DEFAULT_GOALS.
# Описание — текст отклонения: модель увидит его в 'Solution rejected: …'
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

    # По тулам-плагинам разделение такое:
    # tools/base.py     — «могу принять тул в реестр»          (никого не импортирует, кроме cfg)
    # tools/files.py    — «вот мои тула: write, read, ...»     (register_tool при импорте)
    # memory/mcp_client — «вот мои тула: search, read_note...» (register_tool в connect())
    # ph.py             — «connect_memory()» — одна строка, ноль деталей

    # connect_files()
    connect_memory()
    # build_agent()
    # repl()

    # warmup_model()

    # TOCR-мост (ФТ1): тула py-harness под интерфейс Runner (tocr)
    cfg.tocr_runner = HarnessRunner({
        "write":   lambda a: run_write(target=a["path"], content=a["content"]),
        "execute": lambda a: run_execute(source=a["source"]),
        "read":    lambda a: run_read(target=a["path"]),
    })

    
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

    from tocr.store import load_spec
    spec = load_spec(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                                  "tocr-mvp", "examples", "hello-harness.yaml"))
    r = cfg.tocr_runner.exec_card(spec.cards[0])
    print("tocr bridge:", r.ok, r.details)

    agent = Agent()
    while True:
        req = user_input()
        if req is None:
            break
        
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
