"""Runner interface + subprocess adapter. All execution lives here, not in core."""
import subprocess
from dataclasses import dataclass


@dataclass
class CheckResult:
    ok: bool
    returncode: int = 0
    stdout: str = ""
    stderr: str = ""
    details: str = ""


class SubprocessRunner:
    """Executes card.exec steps, then verifies R against spec.result.

    R checks supported in MVP:
      type: process, expect: {stdout_exact, stdout_contains, returncode}
      type: file,    expect: {exists: <path>}
    """

    def __init__(self, cwd: str | None = None):
        self.cwd = cwd

    # -- Runner protocol --
    def call(self, object_name: str, args: dict | None = None):
        """Placeholder for adapter-level objects; MVP executes whole cards."""
        raise NotImplementedError("MVP executes whole cards via exec_card(); "
                                  "per-object dispatch arrives with the LLM adapter")

    def exec_card(self, card) -> CheckResult:
        for step in card.exec:
            p = subprocess.run(step, shell=True, cwd=self.cwd,
                               capture_output=True, text=True, timeout=60)
            if p.returncode != 0:
                return CheckResult(False, p.returncode, p.stdout, p.stderr,
                                   f"exec step failed: {step}")
        return CheckResult(True, 0, p.stdout if card.exec else "", p.stderr, "exec ok")

    def check(self, spec) -> CheckResult:
        r = spec.result
        if r["type"] == "process":
            p = subprocess.run(r["cmd"], shell=True, cwd=self.cwd,
                               capture_output=True, text=True, timeout=60)
            expect = r.get("expect", {})
            ok = True
            why = []
            if "returncode" in expect and p.returncode != expect["returncode"]:
                ok = False; why.append(f"returncode {p.returncode} != {expect['returncode']}")
            if "stdout_exact" in expect and p.stdout.strip() != expect["stdout_exact"]:
                ok = False; why.append(f"stdout {p.stdout.strip()!r} != {expect['stdout_exact']!r}")
            if "stdout_contains" in expect and expect["stdout_contains"] not in p.stdout:
                ok = False; why.append(f"stdout lacks {expect['stdout_contains']!r}")
            return CheckResult(ok, p.returncode, p.stdout, p.stderr, "; ".join(why))
        if r["type"] == "file":
            import os
            path = r.get("expect", {}).get("exists", "")
            ok = os.path.exists(os.path.join(self.cwd or ".", path))
            return CheckResult(ok, 0, details=f"file exists: {path}" if ok else f"missing: {path}")
        raise NotImplementedError(f"result type {r['type']!r} not in MVP")
