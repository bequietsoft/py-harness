"""Ф4: агентская петля — Agent/Res/Task/_sweep из ph.py.
handle — цикл задач: шаг модели, диспетчеризация тулов, проверка целей,
репромпты при провале. 
Фасад ph.py реэкспортирует Agent/Res/Task для тестов.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Callable

import requests

from cfg import cfg
from ui import ui
from model import stream_chat
from tools.base import RUNNERS, VAULT_TOOLS, make_tools
from goals import DEFAULT_GOALS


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

        start_gen_time = time.perf_counter()
        # raw = {"content": ..., "calls": ..., "stats": ...}
        raw = self.chat(self.context, self.tools)
        gen_time = time.perf_counter() - start_gen_time

        msg = {"role": "assistant", "content": raw["content"] or ""}
        if raw["calls"]:
            msg["tool_calls"] = [
                {
                    "id": c["id"],
                    "type": "function",
                    "function": {"name": c["name"],"arguments": c["args"]}
                }
                for c in raw["calls"]]
        self.context.append(msg)

        # ветка message:

        if not raw["calls"]:
            # финальный доклад — тул не нужен
            self.trace.append({"name": "message", "ok": True,
                               "target": "", "error": ""})
            ui.stat(raw["stats"], len(self.context), gen_time=gen_time)
            return Res(
                done=True, content=raw["content"], calls=calls, raw=raw
            )

        # ветка tool:

        last_tool_call = raw["calls"][0]
        calls.append(last_tool_call["name"])

        if len(raw["calls"]) > 1:
            ui.wrn(f"note: {len(raw['calls'])} tool calls; taking first")

        if cfg.debug_show["response_raw"]:
            ui.raw(f"raw: {last_tool_call['name']} "
                   f"{json.dumps(last_tool_call['args'], ensure_ascii=False)}")

        fn = RUNNERS.get(last_tool_call["name"])

        # модель может прислать 'answer' — снимаем до диспетчеризации
        args = {k: v for k, v in last_tool_call["args"].items() if k != "answer"}

        start_tool_time = time.perf_counter()
        tool_report = fn(**args) if fn else \
            f"{cfg.error_tag} no runner for tool '{last_tool_call['name']}'"
        tool_time = time.perf_counter() - start_tool_time
        ok = not tool_report.lower().startswith(f"{cfg.error_tag}")

        # таргет трейса по контракту тула: execute — source, остальные — target
        tkey = "source" if last_tool_call["name"] == "execute" else "target" # TODO плохо - разделить на разные своства
        entry = {
            "name":   last_tool_call["name"],
            "target": last_tool_call["args"].get(tkey, ""),
            "error":  "" if ok else tool_report.splitlines()[0],
            "ok":     ok,
        }
        if last_tool_call["name"] in VAULT_TOOLS:
            entry["result"] = tool_report
        self.trace.append(entry)

        ui.stat(raw["stats"], len(self.context), gen_time=gen_time, tool_time=tool_time)

        
        if ok:
            if last_tool_call["name"] in VAULT_TOOLS:
                ui.mem(tool_report) # успешный отчёт vault-тула — цвет memory
            else:
                ui.tool_report(last_tool_call["name"], tool_report)
        else:
            ui.err(tool_report) # любая ошибка — цвет ошибки, без исключений


        return Res(
            done=False, content=raw["content"], calls=calls, raw=raw,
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
            ui.err(f"{cfg.error_tag} goals unmet after {res.runs} step(s)")
        return res

    def handle(self, task: Task | str, budget: int | None = None) -> Res:
        # подхватить задачу на входе, используется при тестировании ?!
        if isinstance(task, str):
            task = Task(task)

        self.trace = [] # каждая задача с чистой трассы
        self.goals = task.goals or DEFAULT_GOALS
        self.context.append({"role": "user", "content": task.text})
        self._pending = None
        calls: list[str] = []
        budget = budget or task.budget or self.max_runs

        for run in range(budget + 1): # потолок вызовов модели budget+1
            
            # шаг модели:
            try:
                res = self._step(self._pending, calls)
            except (requests.RequestException, json.JSONDecodeError) as e:
                ui.err(f"{cfg.error_tag} backend request failed: {type(e).__name__}: {e}")
                return Res(done=True, ok=False, runs=run + 1)

            # шаг харнес:

            res.runs = run + 1
            self._pending = None

            if run == budget:
                res.done = True # потолок: done - цели обязаны отработать ?! что за комент 

            # бюджет = успешные вызовы тулов: бюджетный успех завершает
            # решение: цели 'done' проверяются на нём же, без нового хода
            # ?! вот спорный код 
            solved = sum(1 for e in self.trace
                         if e["ok"] and e["name"] != "message") 
            if res.tool and self.trace[-1]["ok"] and solved >= budget:
                res.done = True

            # проверка условий
            fails = self._validate_goals(res)
            if fails:
                if run < budget:
                    self._pending = self._tool_msg(
                        res, "Solution rejected: " + "; ".join(fails)
                                + ". Search for another way — one tool call per reply.")
                    continue
                else:
                    return self._finish(res, ok=False)   
            # условия выполнены:

            if res.done:
                return self._finish(res, ok=True)
            
            if run < budget:
                self._pending = self._tool_msg(
                    res, "Reply with a short report to the user now.")
                continue

            raise RuntimeError( # недостижимо: не-done без fails
                "task loop: no done, no fails on ceiling")

           

        raise RuntimeError("task loop: ceiling without finish")  # недостижимо

    def _validate_goals(self, res):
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
        return fails
                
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
        # TODO сохранять в memory как task-tool-res ?
        for i, m in enumerate(history[1:-1]):
            s = len(m.get("content", ""))
            if m.get("role") == "tool" and s > cfg.tool_sweep_limit:
                ui.hrn(f"harness: sweep {s} bytes")
                head = m["content"].strip().splitlines()[0][:80]
                history[i + 1] = dict(m, content=f"[{head} … output removed — "
                                                "covered by your report above]")
        return history

