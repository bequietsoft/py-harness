import io
import os
import sys
import shutil
import contextlib

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import src.ph as ph

cfg = ph.cfg

def fresh_sandbox():
    shutil.rmtree(ph.cfg.home, ignore_errors=True)
    os.makedirs(ph.cfg.home)

def _resp(content="", calls=()):
    return {"content": content,
            "calls": [{"id": f"c{i}", "name": n, "args": a}
                      for i, (n, a) in enumerate(calls)],
            "stats": {}}

# ────────────────────────────── tools ──────────────────────────────

def test_write_read_roundtrip():
    fresh_sandbox()
    r = ph.run_write("a.txt", "hello")
    assert r.startswith("saved"), r
    r = ph.run_read("a.txt")
    assert "hello" in r, r

def test_identical_write_rejected():
    fresh_sandbox()
    ph.run_write("a.txt", "hello")
    r = ph.run_write("a.txt", "hello")
    assert r.startswith(f"{cfg.error_tag}:"), r
    assert "identical" in r, r

def test_escape_sandbox_rejected():
    fresh_sandbox()
    r = ph.run_write("../evil.txt", "x")
    assert r.startswith(f"{cfg.error_tag}:"), r
    r = ph.run_read("../../etc/passwd")
    assert r.startswith(f"{cfg.error_tag}:"), r
    assert not os.path.exists("evil.txt"), "файл записался снаружи песочницы"

def test_absolute_path_behavior():      # документирует решение №5
    fresh_sandbox()
    ph.run_write("/sub/x.txt", "v")
    r = ph.run_read("sub/x.txt")
    assert r.startswith("file"), r      # абсолютный путь тихо внутрь песочницы

def test_list_hides_artifacts():
    fresh_sandbox()
    ph.run_write("main.cpp", "int main(){}")
    open(ph.sandbox_path("main.exe"), "wb").close()
    r = ph.run_list("")
    assert "main.cpp" in r, r
    assert "main.exe" not in r, r

def test_execute_source_semantics():
    fresh_sandbox()
    r = ph.run_execute(source="a.cpp")
    assert r.startswith(f"{cfg.error_tag}:") and "not found" in r, r   # файла нет
    ph.run_write("a.cpp", "int main(){}")
    ph.run_write("b.cpp", "int main(){}")
    r = ph.run_execute(source="a.cpp")
    assert "build ok" in r, r          # два исходника — не помеха: путь явный
    r = ph.run_execute(source="missing.cpp")
    assert r.startswith(f"{cfg.error_tag}:") and "not found" in r, r
    r = ph.run_execute(source="a.txt")
    assert r.startswith(f"{cfg.error_tag}:") and "cannot execute" in r, r


# ────────────────────────────── goals ──────────────────────────────

def test_goals_loop_mock():
    """write → execute → финальный доклад. Трейс фиксирует шаги,
    каждый tool_call закрыт tool-сообщением."""
    ph.clear_sandbox()
    seq = [
        _resp(calls=[("write", {"target": "helloworld.cpp",
                                "content": "int main(){}"})]),
        _resp(calls=[("execute", {"source": "helloworld.cpp"})]),
        _resp(content="Готово."),
    ]
    agent = ph.Agent(chat=lambda msgs, tools: seq.pop(0))
    res = agent.handle("make helloworld.cpp and run")

    assert res.done and res.tool is None, res
    assert res.calls == ["write", "execute"], res.calls
    assert ph.sandbox_has("helloworld.cpp")
    assert ph.sandbox_exe_fresh("helloworld.cpp"), "не собран"
    assert [e["name"] for e in agent.trace] == ["write", "execute", "message"]
    assert all(e["ok"] for e in agent.trace), agent.trace
    tool_msgs = [m for m in agent.context if m["role"] == "tool"]
    assert len(tool_msgs) == 2, tool_msgs
    assert all(m["tool_call_id"] for m in tool_msgs), tool_msgs

def test_goal_written_not_built():
    """Цель 'записал — собери': доклад после write отклоняется,
    после execute задача закрывается."""
    ph.clear_sandbox()
    seq = [
        _resp(calls=[("write", {"target": "helloworld.cpp",
                                "content": "int main(){}"})]),
        _resp(content="Сохранил."),                       # попытка закончить
        _resp(calls=[("execute", {"source": "helloworld.cpp"})]),
        _resp(content="Готово."),
    ]
    agent = ph.Agent(chat=lambda msgs, tools: seq.pop(0), max_runs=4)
    res = agent.handle("make helloworld.cpp and run")

    assert res.ok, res
    assert ph.sandbox_exe_fresh("helloworld.cpp"), "execute не выполнен"
    joined = " ".join((m.get("content") or "") for m in agent.context)
    assert "not built and run" in joined, joined          # отклонение дошло до модели

def test_edge_success_tool_at_budget():
    """Краевой ход: успешный execute на границе бюджета закрывает задачу
    без финального доклада — цели 'done' проверены честно."""
    ph.clear_sandbox()
    seq = [
        _resp(calls=[("write", {"target": "helloworld.cpp",
                                "content": "int main(){}"})]),
        _resp(calls=[("execute", {"source": "helloworld.cpp"})]),
    ]
    agent = ph.Agent(chat=lambda msgs, tools: seq.pop(0), max_runs=2)
    res = agent.handle("make helloworld.cpp and run", budget=2)

    assert res.ok, res
    assert res.calls == ["write", "execute"], res.calls
    assert ph.sandbox_exe_fresh("helloworld.cpp"), "не собран"

def test_give_up_loop_mock():
    """Действие проваливается весь бюджет: ok=False, ровно budget+1 опросов."""
    ph.clear_sandbox()
    counter = {"n": 0}
    def chat(msgs, tools):
        counter["n"] += 1
        return _resp(calls=[("read", {"target": "nope.txt"})])
    agent = ph.Agent(chat=chat, max_runs=3)
    res = agent.handle("read nope.txt")

    assert res is not None and not res.ok, res
    assert counter["n"] == agent.max_runs + 1, counter
    assert res.calls == ["read"] * (agent.max_runs + 1), res.calls
    joined = " ".join((m.get("content") or "") for m in agent.context)
    assert "Solution rejected" in joined, joined          # текст отказа — от цели

def test_malformed_tool_call_retry():
    """Протухший синтаксис = невыполненная цель 'reply must be clean': отбой по бюджету."""
    ph.clear_sandbox()
    counter = {"n": 0}
    def chat(msgs, tools):
        counter["n"] += 1
        return {"content": "<function=write><parameter=target>x.cpp</parameter>",
                "calls": [], "stats": {}}
    agent = ph.Agent(chat=chat, max_runs=3)
    res = agent.handle("write x.cpp")

    assert res is not None and not res.ok, res
    assert counter["n"] == agent.max_runs + 1, counter
    joined = " ".join((m.get("content") or "") for m in agent.context)
    assert "malformed tool-call markup" in joined, joined

def test_malformed_then_recover():
    """Один протухший вызов → модель переделывает → доводится до execute → done."""
    ph.clear_sandbox()
    _malformed = {"content": "<function=write><parameter=target>x.cpp</parameter>",
                  "calls": [], "stats": {}}
    seq = [
        _malformed,
        _resp(calls=[("write", {"target": "x.cpp", "content": "int main(){}"})]),
        _resp(content="Создал файл."),                    # отклонится: не собран
        _resp(calls=[("execute", {"source": "x.cpp"})]),
        _resp(content="Готово."),
    ]
    agent = ph.Agent(chat=lambda msgs, tools: seq.pop(0), max_runs=5)
    res = agent.handle("write x.cpp")

    assert res.done, res
    assert res.calls == ["write", "execute"], res.calls
    assert ph.sandbox_exe_fresh("x.cpp")

def test_trace_resets_per_task():
    """Трейс каждой задачи чист: долги прошлой задачи не переносятся."""
    ph.clear_sandbox()
    seq = [
        _resp(content="Привет!"),                         # q0: чистый доклад
        _resp(calls=[("write", {"target": "helloworld.cpp",
                                "content": "int main(){}"})]),
        _resp(calls=[("execute", {"source": "helloworld.cpp"})]),
        _resp(content="Готово."),
    ]
    agent = ph.Agent(chat=lambda msgs, tools: seq.pop(0))
    agent.handle("hi")
    res = agent.handle("make helloworld.cpp and run")

    assert res.ok, res
    assert [e["name"] for e in agent.trace] == ["write", "execute", "message"]

def test_custom_goals_in_task():
    """Кастомная цель едёт с задачей: решение без чтения отклоняется,
    модель ищет новое — читает — задача закрывается."""
    ph.clear_sandbox()
    ph.run_write("x.cpp", "// seeded")             # файл уже есть
    must_read = ph.Goal(
        "the file must be read before finishing",
        check=lambda a, r: None if any(
            e["name"] == "read" and e["ok"] for e in a.trace)
            else "no successful 'read' in this task",
        at="done",
    )
    seq = [
        _resp(calls=[("write", {"target": "x.cpp", "content": "int main(){}"})]),
        _resp(content="Записал."),                    # отклонено: чтения не было
        _resp(calls=[("read", {"target": "x.cpp"})]),
        _resp(content="Прочитал."),
    ]
    agent = ph.Agent(chat=lambda msgs, tools: seq.pop(0), max_runs=4)
    res = agent.handle(ph.Task("read x.cpp", goals=[must_read]))

    assert res.ok, res
    assert res.calls == ["write", "read"], res.calls
    joined = " ".join((m.get("content") or "") for m in agent.context)
    assert "no successful 'read'" in joined, joined   # отклонение дошло до модели

def test_empty_reply_rejected():
    """Пустой доклад = невыполненная цель 'non-empty report':
    отклонение, репромпт, закрытие на содержательном ответе."""
    ph.clear_sandbox()
    seq = [
        _resp(content=""),                 # пустой доклад — отклонение
        _resp(content="Файл пуст."),
    ]
    agent = ph.Agent(chat=lambda msgs, tools: seq.pop(0), max_runs=3)
    res = agent.handle("list")

    assert res.ok, res
    joined = " ".join((m.get("content") or "") for m in agent.context)
    assert "final reply is empty" in joined, joined

# ────────────────────────────── goal: note cited ──────────────────────

class _FakeAgent:
    def __init__(self, trace):
        self.trace = trace

class _FakeRes:
    def __init__(self, content):
        self.content = content

def test_goal_note_cited():
    """Цель 'доклад цитирует прочитанную заметку': по трейсу read_note."""
    ag = _FakeAgent(trace=[{"name": "read_note", "ok": True,
                            "result": "note: vaults/test/02. Статическая память.md\n..."}])
    ok = _FakeRes("Отчёт по заметке 02. Статическая память.md")
    bad = _FakeRes("Всё изучено, всё хорошо")
    assert ph._g_note_cited(ag, ok) is None
    assert ph._g_note_cited(ag, bad) is not None

def test_goal_note_cited_skips():
    """Нет read_note / пустой доклад — цель молчит."""
    ag = _FakeAgent(trace=[{"name": "write", "ok": True, "result": "saved"}])
    assert ph._g_note_cited(ag, _FakeRes("Готово.")) is None
    assert ph._g_note_cited(ag, _FakeRes("")) is None      # ловит _g_report_present

def test_goal_note_cited_error_only():
    """Ошибочные чтения не требуют цитаты."""
    ag = _FakeAgent(trace=[{"name": "read_note", "ok": False,
                            "result": "error: note 'x' not found"}])
    assert ph._g_note_cited(ag, _FakeRes("Заметка не найдена.")) is None

def test_goal_note_cited_repeat_read():
    """Сокращённый повтор (2x) сохраняет заголовок — цитируемо."""
    ag = _FakeAgent(trace=[{"name": "read_note", "ok": True,
                            "result": "note: 02. Статическая память.md\n"
                                      "note: this note was already read (2x) — shortened re-show:\n..."}])
    assert ph._g_note_cited(ag, _FakeRes("Изучено: 02. Статическая память.md")) is None

# ────────────────────────────── trim (по факту) ──────────────────────

def _hist(n_tasks: int) -> list:
    hist = [{"role": "system", "content": "s"}]
    for i in range(n_tasks):
        hist += [{"role": "user", "content": f"task {i}"},
                 {"role": "assistant", "content": "",
                  "tool_calls": [{"id": f"c{i}", "type": "function",
                                  "function": {"name": "list", "arguments": {}}}]},
                 {"role": "tool", "tool_call_id": f"c{i}", "content": "ok"}]
    return hist

def test_trim_off_when_under_budget():
    """Факт в бюджете — контекст не трогается вовсе."""
    hist = _hist(3)
    assert ph.trim(hist, 100) == hist

def test_trim_by_fact_drops_old_keeps_tail():
    """Перелив факта: свежий хвост пропорционально сохранён, пары целы,
    головы-tool без вызова не остаётся."""
    hist = _hist(20)                        # 61 сообщение
    out = ph.trim(hist, real_used=8000)   # бюджет 2457 → keep ≈ 18
    assert out[0]["role"] == "system", out[0]
    assert 2 < len(out) < len(hist), len(out)
    assert out[-1] == hist[-1], out[-1]     # свежий хвост цел
    assert out[1]["role"] != "tool", out[1] # результат не оторван от вызова
    for i in range(1, len(out)):            # каждая пара call/result неразрывна
        if out[i]["role"] == "tool":
            prev = out[i - 1]
            assert prev["role"] == "assistant" and prev.get("tool_calls"), (i, prev)
            assert out[i]["tool_call_id"] == prev["tool_calls"][0]["id"], i


ALL_TESTS = [
    test_write_read_roundtrip,
    test_identical_write_rejected,
    test_escape_sandbox_rejected,
    test_absolute_path_behavior,
    test_list_hides_artifacts,
    test_execute_source_semantics,
    test_goals_loop_mock,
    test_goal_written_not_built,
    test_edge_success_tool_at_budget,
    test_give_up_loop_mock,
    test_malformed_tool_call_retry,
    test_malformed_then_recover,
    test_trace_resets_per_task,
    test_custom_goals_in_task,
    test_empty_reply_rejected,
    test_trim_off_when_under_budget,
    test_trim_by_fact_drops_old_keeps_tail,
    test_goal_note_cited,
    test_goal_note_cited_skips,
    test_goal_note_cited_error_only,
    test_goal_note_cited_repeat_read,
]


@contextlib.contextmanager
def _muted():
    """Гасит вывод теста: Python-принты и подпроцессы (g++, exe).
    Вывод буферизуется — достаём его только при падении."""
    sys.stdout.flush()
    saved_fd = os.dup(1)
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)                    # подпроцессы пишут в fd 1 — туда же
    real_stdout = sys.stdout
    sys.stdout = io.StringIO()             # принты идут в буфер
    try:
        yield sys.stdout
    finally:
        os.dup2(saved_fd, 1)
        os.close(saved_fd)
        os.close(devnull)
        sys.stdout = real_stdout

def run_all():
    failed = []
    for t in ALL_TESTS:
        with _muted() as buf:
            try:
                t()
            except Exception as e:
                failed.append((t.__name__,
                               f"{type(e).__name__}: {e}\n--- вывод теста ---\n{buf.getvalue()}"))
    print(f"{len(ALL_TESTS) - len(failed)}/{len(ALL_TESTS)} done")
    if failed:
        print("fails: " + ", ".join(n for n, _ in failed))
        for name, err in failed:
            print(f"\n[{name}]\n{err}")
        sys.exit(1)                        # .sh не пойдёт в t2 на красных юнитах
    print("passed")

run_all()
