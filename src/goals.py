import os
import re

from cfg import cfg


# ────────────────────────────── goals ──────────────────────────────

# Адаптер (конвертер): постчек → цель уровня done
def _goals_from_postchecks(postchecks) -> list:
    """Постчек = цель уровня done: тот же инвариант работает в живой петле
    (отклонение + репромпт), а не только после выхода из handle.
    Дефолтные цели сохраняются всегда — постчеки их дополняют."""
    return DEFAULT_GOALS + [
        Goal(
            describe=desc,
            check=lambda a, r, fn=fn, desc=desc: None if fn(a, r) else desc,
            at="done",
        )
        for desc, fn in postchecks
    ]


from dataclasses import dataclass
from typing import Callable

@dataclass
class Goal:
    """Инвариант действий. 
    check(agent, res) 
        -> None — цель достигнута,
        -> строка — цель не выполнена (текст уходит модели в репромпт).
    at='every' — проверяется каждый шаг, at='done' — при попытке завершить.
    Граница ответственности: цели описывают только то, что харнесс умеет
    проверить механически; полноту решения пользователь судит по докладу."""
    describe: str
    check: Callable
    at: str = "every" # "every" | "done"


BUILD_EXT = {".cpp", ".py"}   # TODO после Ф2 импортируется из tools (единый источник)

def _g_last_action_ok(agent, res) -> str | None:
    if agent.trace and not agent.trace[-1]["ok"]:
        return "action failed: " + (agent.trace[-1]["error"] or "unknown")
    return None

def _g_clean_reply(agent, res) -> str | None:
    # протухший формат tool-call от модели (чужой синтаксис '<function=…>/<parameter=…>')
    LEAK_RE = re.compile(r"<\s*(function|parameter)\b[=>]")
    if LEAK_RE.search(res.content or ""):
        return "reply contains malformed tool-call markup"
    return None

def _g_brief_before_tool(agent, res) -> str | None:
    if res.tool is None:
        return None
    if len(res.content or "") > cfg.max_sentence:
        return (f"Before a tool call, at most 1-2 short sentences (maximum {cfg.max_sentence} chars). "
                "Do not paste code or long text in the reply.")
    return None

def _g_kb_read_before_report(agent, res) -> str | None:
    """search открывает долг: доклад о vault возможен только после
    успешного read_note. Долг закрывает любой успешный read_note."""
    if not res.done or res.tool is not None:
        return None
    last_read, last_search = -1, -1
    for i, e in enumerate(agent.trace):
        if e["name"] == "read_note" and e["ok"]:
            last_read = i
        elif e["name"] == "search" and e["ok"]:
            last_search = i
    if last_search > last_read:
        return ("search results are pointers — call read_note "
                "on the best hit before reporting")
    return None

def _g_written_source_built(agent, res) -> str | None:
    """Постусловие write: исполняемый исходник, записанный в этой задаче,
    должен быть собран и запущен успешным execute после записи.
    Инвариант над всей трассой задачи: порядок действий не важен,
    переписывания и удаления учитываются автоматически."""
    last = -1
    for i, e in enumerate(agent.trace):
        if e["name"] == "write" and e["ok"] and \
           os.path.splitext(e["target"])[1].lower() in BUILD_EXT:
            last = i
    if last < 0:
        return None
    if any(e["name"] == "execute" and e["ok"] for e in agent.trace[last:]):
        return None
    return "source file written but not built and run — call 'execute' first"

def _g_report_present(agent, res) -> str | None:
    """Инвариант завершения: финальный доклад обязан существовать.
    Пустой content при закрытии задачи — это неответ, а не решение.
    Краевой успех тула (tool is not None) не наказываем — там доклада
    и не предполагается: цель уже проверена на предыдущих успехах."""
    if res.done and res.tool is None and not (res.content or "").strip():
        return "final reply is empty"
    return None

# TODO довести до реального языка а не только русского
def _g_report_language(agent, res) -> str | None:
    if res.done and res.tool is None \
       and re.search(r"[а-яёА-ЯЁ]", res.content or "") is None:
        return "final report must be in the chat language"
    return None

_NOTE_HEADER_RE = re.compile(r"^note: (.+)$", re.MULTILINE)

def _g_note_cited(agent, res) -> str | None:
    if not (res.content or "").strip():
        return None    # пустой доклад — дело _g_report_present;
                       # на краю бюджета (run == budget) доклада нет вовсе
    reads = [c for c in agent.trace if c["name"] == "read_note" and c.get("ok")]
    if not reads:
        return None
    names = []
    for c in reads:
        m = _NOTE_HEADER_RE.search(c.get("result") or "")
        if m:
            names.append(os.path.basename(m.group(1).strip()))
    if not names:
        return None
    final = res.content or ""
    for n in names:
        stem = os.path.splitext(n)[0]
        if n in final or stem in final:
            return None
    return (f"final report must cite the name of a note you actually read "
            f"(one of: {', '.join(sorted(set(names)))})")

def _g_note_top(agent, res):
    """Доклад опирается на первый хит последнего поиска.
    e10-кейс: модель взяла [2] из 8 и ушла в Catch2 — выбор хита
    не доверяем модели, проверяет харнес."""
    s = next((e for e in reversed(agent.trace)
              if e["name"] == "search" and e.get("ok") and e.get("result")), None)
    if s is None:
        return None
    line = s["result"].strip().splitlines()[0]
    name = line[4:].split(" (score")[0].strip().split("/")[-1]
    if not name or name in res.content:
        return None
    return f"the report must be based on the top search hit: {name}"

def _g_no_sandbox_memo(agent, res):
    """Vault-сводки не складываются в песочницу кода.
    e10: после ошибки write_note модель записала сводку через write
    в sandbox/мемориум/ — запрещено и промптом, и разделением доменов."""
    used_memory = any(e["name"] in ("search", "read_note") for e in agent.trace)
    if not used_memory:
        return None
    if any(e["name"] == "write" and e["ok"] for e in agent.trace):
        return "do not save vault summaries into the code sandbox — report to the user instead"
    return None

DEFAULT_GOALS = [
    Goal("every action must succeed",                 _g_last_action_ok,        "every"),
    Goal("reply must be clean tool-call format",      _g_clean_reply,           "every"),
    Goal("reply before a tool call is brief",         _g_brief_before_tool,     "every"),
    Goal("final report cites a read note",            _g_note_cited,            "done"),
    Goal("vault summaries must not be saved into the sandbox",            
                                                      _g_no_sandbox_memo,           "done"),
    Goal("report must be based on the top search hit",
                                                      _g_note_top,              "done"),
    Goal("vault report requires a read_note",         _g_kb_read_before_report, "done"),
    Goal("task ends with a non-empty report",         _g_report_present,        "done"),
    Goal("a written program is built and run before finishing",
                                                      _g_written_source_built,  "done"),
    Goal("final report must be in the chat language", _g_report_language,       "done"),
]
