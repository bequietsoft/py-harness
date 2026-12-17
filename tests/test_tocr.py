"""ФТ1-инвариант: мост тулов py-harness под интерфейс Runner (tocr).

Запуск без модели и без живых тулов:
    python tests/test_tocr.py
Диспетчер — локальный (_local_dispatch), песочница — временный каталог.
Проверяет контракт моста: свёртка останавливается на первой проходящей
карте, отсутствующий тул даёт явный KeyError, parse_report держит
регламент отчётов py-harness. Инвариант ФТ8: тест не оставляет песочниц.
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (os.path.join(ROOT, "src"), os.path.join(ROOT, "tocr-mvp")):
    if p not in sys.path:
        sys.path.insert(0, p)

import tocr_harness  # noqa: E402
from tocr.store import load_spec  # noqa: E402


def run_sweep(runner, spec):
    """Свёртка: карты в E-порядке, первая с R OK останавливает прогон."""
    for c in sorted(spec.cards, key=lambda c: c.mass.get("hours", 0)):
        ex = runner.exec_card(c)
        if not ex.ok:
            continue
        ch = runner.check(spec)
        return c.id, ch.ok
    return None, False


def t_direct():
    sbx = tempfile.mkdtemp(prefix="tocr-sbx-")
    try:
        runner = tocr_harness.HarnessRunner(
            tocr_harness._local_dispatch(sbx), cwd=sbx)
        spec = load_spec(os.path.join(ROOT, "tocr-mvp", "examples",
                                      "hello-harness.yaml"))
        cid, ok = run_sweep(runner, spec)
        return ok and cid == "harness-direct", f"first card={cid}, R ok={ok}"
    finally:
        shutil.rmtree(sbx, ignore_errors=True)


def t_missing_tool():
    runner = tocr_harness.HarnessRunner({})  # без тулов и без резерва
    try:
        runner.check({"result": {"type": "process", "cmd": "echo hi",
                                 "expect": {}}})
    except KeyError:
        return True, "KeyError as contracted"
    finally:
        runner.cleanup()  # раннер владеет своей песочницей — сам её и убирает
    return False, "silent fallback detected"


def t_parse_report():
    cases = [
        ("error: boom", False),
        ("ok: fine", True),
        ({"ok": False, "data": "boom"}, False),
        ({"ok": True, "data": "fine"}, True),
        (None, False),
    ]
    for rep, want in cases:
        ok, _ = tocr_harness.parse_report(rep)
        if ok != want:
            return False, f"parse_report({rep!r}) -> {ok}, want {want}"
    return True, "5 cases"


TESTS = [("direct-first-card", t_direct),
         ("missing-tool-keyerror", t_missing_tool),
         ("parse-report-contract", t_parse_report)]


def main():
    failed = []
    for name, fn in TESTS:
        try:
            ok, msg = fn()
        except Exception as e:
            import traceback; traceback.print_exc()
            ok, msg = False, f"{type(e).__name__}: {e}"
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {msg}")
        if not ok:
            failed.append(name)
    if failed:
        print(f"FAILED: {', '.join(failed)}")
        return 1
    print("tocr bridge: all green")
    return 0


if __name__ == "__main__":
    sys.exit(main())
