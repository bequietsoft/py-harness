"""ФT1: HarnessRunner — адаптер тулов py-harness под интерфейс Runner (tocr).

Ядро tocr не знает о py-harness: этот файл — единственный мост.
Подключение в ph.py при connect_* (Ф5) — одна строка:
```
    from src.tocr_harness import HarnessRunner
    runner = HarnessRunner({
        "write":   lambda a: run_write(**a),
        "execute": lambda a: run_execute(**a),
        "read":    lambda a: run_read(**a),
    })
```
Контракт тула в диспетчере: fn(args: dict) -> report.
report — строка (ведущее "error" = ошибка тула, регламент py-harness)
или объект с полями .ok / .data.

Канонические имена объектов:
  write   — создать/перезаписать файл в песочнице
  execute — выполнить команду в песочнице
  read    — прочитать файл из песочницы

Молчаливых фолбэков нет: отсутствующий тул — явная ошибка чека.
Резерв subprocess включается флагом use_subprocess=True (лаба без
подключенных тулов); там же выполняется подмена python3 -> sys.executable.
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import shutil
import tempfile

_ROOT = pathlib.Path(__file__).resolve().parents[2]
_TOCR = _ROOT / "tocr"
if str(_TOCR) not in sys.path:
    sys.path.insert(0, str(_TOCR))

from tocr.runner import CheckResult  # noqa: E402


def parse_report(rep) -> tuple[bool, str]:
    """report тула -> (ok, text). Строка с ведущим 'error' = ошибка (регламент)."""
    if rep is None:
        return False, "tool returned None"
    if isinstance(rep, str):
        return not rep.strip().lower().startswith(f"{cfg.error_tag}"), rep
    if isinstance(rep, dict):
        return bool(rep.get("ok", True)), str(rep.get("data", rep))
    ok = getattr(rep, "ok", True)
    data = getattr(rep, "data", None)
    return bool(ok), str(data if data is not None else rep)


class HarnessRunner:
    """Тулы py-harness под интерфейсом Runner: exec_card + check."""

    def __init__(self, dispatch: dict | None = None,
                 use_subprocess: bool = False, cwd: str | None = None):
        self.d = dict(dispatch or {})
        self.use_subprocess = use_subprocess
        self._owns_cwd = cwd is None
        self.cwd = cwd or tempfile.mkdtemp(prefix="tocr-sbx-")

    def cleanup(self):
        """Удалить песочницу, если она создана самим раннером."""
        if self._owns_cwd:
            shutil.rmtree(self.cwd, ignore_errors=True)

    # -- внутреннее --

    def _tool(self, name: str):
        if name in self.d:
            return self.d[name]
        if self.use_subprocess and name == "execute":
            return None  # резерв обрабатывается на месте вызова
        raise KeyError(
            f"tool {name!r} не передан в диспетчер HarnessRunner; "
            f"передай тула py-harness или включи use_subprocess=True")

    def _run_local(self, cmd: str) -> tuple[int, str, str]:
        if cmd.split() and cmd.split()[0] in ("python", "python3"):
            cmd = " ".join([sys.executable] + cmd.split()[1:])
        p = subprocess.run(cmd, shell=True, cwd=self.cwd,
                           capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout, p.stderr

    # -- Runner protocol --

    def call(self, name: str, args: dict | None = None):
        return self._tool(name)(dict(args or {}))

    def exec_card(self, card) -> CheckResult:
        """Шаги карты: dict {tool, args} -> диспетчер; str -> execute/резерв."""
        for step in card.exec:
            if isinstance(step, dict):
                tool = step.get("tool", "")
                args = dict(step.get("args", {}))
                ok, text = parse_report(self._tool(tool)(args))
                if not ok:
                    return CheckResult(False, details=f"{tool} failed: {text.strip()}")
            else:
                fn = self._tool("execute")
                if fn is None:  # subprocess-резерв
                    rc, out, err = self._run_local(step)
                    if rc != 0:
                        return CheckResult(False, rc, out, err,
                                           f"exec step failed: {step}")
                else:
                    ok, text = parse_report(fn({"cmd": step}))
                    if not ok:
                        return CheckResult(False, details=f"execute failed: {text.strip()}")
        return CheckResult(True, details="exec ok")

    def check(self, spec) -> CheckResult:
        r = spec.result if hasattr(spec, "result") else spec["result"]
        t = r["type"]

        if t == "process":
            src = r.get("source") or r.get("cmd") or ""
            fn = self._tool("execute")
            if fn is None:  # subprocess-резерв: cmd — готовая shell-команда
                rc, out, err = self._run_local(r.get("cmd", ""))
            else:           # живой тул: source — собрать и запустить
                ok, text = parse_report(fn({"source": src}))
                rc, out, err = (0, text, "") if ok else (1, "", text)
           
            expect = r.get("expect", {})
            why = []
            if "returncode" in expect and rc != expect["returncode"]:
                why.append(f"returncode {rc} != {expect['returncode']}")
            if "stdout_exact" in expect and out.strip() != expect["stdout_exact"]:
                why.append(f"stdout {out.strip()!r} != {expect['stdout_exact']!r}")
            if "stdout_contains" in expect and expect["stdout_contains"] not in out:
                why.append(f"stdout lacks {expect['stdout_contains']!r}")
            return CheckResult(not why, rc, out, err, "; ".join(why) or "R OK")
        
        if t == "file":
            path = r.get("expect", {}).get("exists", "")
            fn = self._tool("read")
            if fn is None:
                ok = pathlib.Path(self.cwd or ".", path).exists()
                return CheckResult(bool(ok),
                                   details=f"file exists: {path}" if ok else f"missing: {path}")
            ok, text = parse_report(fn({"path": path}))
            return CheckResult(ok,
                               details=f"read ok: {path}" if ok else f"read failed: {text.strip()}")
        raise NotImplementedError(f"result type {t!r} not in adapter")


# -- самопроверка: python src/tocr_harness.py --------------------------------

def _local_dispatch(sbx: str) -> dict:
    """Минимальный диспетчер для самопроверки. На живой лабе заменяется
    тулами py-harness (run_write/run_execute/run_read)."""
    def write(a):
        p = pathlib.Path(sbx, a["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(a["content"], encoding="utf-8")
        return f"ok: wrote {a['path']}"

    def read(a):
        p = pathlib.Path(sbx, a["path"])
        if not p.exists():
            return f"{cfg.error_tag} no such file: {a['path']}"
        return p.read_text(encoding="utf-8")

    def execute(a):
        src = a.get("source") or ""
        cmd = a.get("cmd") or ""
        if src:  # новый контракт: собрать и запустить исходник из песочницы
            p = pathlib.Path(sbx, src)
            if not p.exists():
                return f"{cfg.error_tag} no such file: {src}"
            runner = HarnessRunner(use_subprocess=True, cwd=sbx)
            if src.endswith((".cpp", ".cc", ".c")):
                exe = pathlib.Path(src).stem + (".exe" if os.name == "nt" else "")
                rc, out, err = runner._run_local(f'g++ "{src}" -o "{exe}"')
                if rc != 0:
                    return f"{cfg.error_tag} compile rc={rc}: {err.strip()}"
                rc, out, err = runner._run_local(f'"{exe}"')
            else:  # .py и прочее — как скрипт
                rc, out, err = runner._run_local(f'"{sys.executable}" "{src}"')
            return out if rc == 0 else f"{cfg.error_tag} rc={rc}: {err.strip()}"
        if cmd:  # старый контракт: готовая shell-команда
            rc, out, err = HarnessRunner(use_subprocess=True, cwd=sbx)._run_local(cmd)
            return out if rc == 0 else f"{cfg.error_tag} rc={rc}: {err.strip()}"
        return "error: execute needs 'source' or 'cmd'"


    return {"write": write, "read": read, "execute": execute}


def main():
    from tocr.store import load_spec

    runner = HarnessRunner(None)
    runner.d = _local_dispatch(runner.cwd)  # диспетчер запоминает песочницу
    try:
        spec = load_spec(str(_TOCR / "examples" / "hello-harness.yaml"))

        print(f"Running S(R={spec.id}) via HarnessRunner:")
        for c in sorted(spec.cards, key=lambda c: c.mass.get("hours", 0)):
            ex = runner.exec_card(c)
            if not ex.ok:
                print(f"  [FAIL exec] {c.id}: {ex.details}")
                continue
            ch = runner.check(spec)
            print(f"  [{'R OK' if ch.ok else 'R FAIL (' + ch.details + ')'}] {c.id}")
            if ch.ok:
                print("  -> first passing card reached, stopping the sweep.")
                break
    finally:
        runner.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
