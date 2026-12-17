"""tocr CLI: rank | crossover | run | audit."""
import argparse
from .store import load_spec
from .core import mass_in_currency, energy, crossover, COMPLEXITY
from .runner import SubprocessRunner


def _ranked(spec, n: float):
    rows = []
    for c in spec.cards:
        m = mass_in_currency(c.mass, spec.weights)
        rows.append((m, c, energy(m, c.complexity, n)))
    rows.sort(key=lambda x: x[2])
    return rows


def cmd_rank(spec, n: float) -> str:
    lines = [f"S(R={spec.id}) at n={n:g}, sorted by E = M*f(n)^2:"]
    for i, (m, c, e) in enumerate(_ranked(spec, n), 1):
        lines.append(f"{i}. {c.id:<22} E={e:>14.2f}  M={m:>10.2f}  f={c.complexity}")
    return "\n".join(lines)


def cmd_crossover(spec) -> str:
    lines = ["Crossover n* (when the heavier-but-slower card overtakes):"]
    for a in spec.cards:
        for b in spec.cards:
            if a is b:
                continue
            ma, mb = mass_in_currency(a.mass, spec.weights), mass_in_currency(b.mass, spec.weights)
            nstar = crossover(ma, a.complexity, mb, b.complexity)
            label = f"never" if nstar is None else f"n* = {nstar:.4g}"
            lines.append(f"  {b.id} overtakes {a.id}: {label}")
    return "\n".join(lines)


def cmd_run(spec, only: str | None) -> str:
    runner = SubprocessRunner()
    lines = [f"Running S(R={spec.id}):"]
    for m, c, e in _ranked(spec, 1.0):
        if only and c.id != only:
            continue
        if not c.exec:
            lines.append(f"  [skip] {c.id}: no exec steps (planning-only card)")
            continue
        ex = runner.exec_card(c)
        if not ex.ok:
            lines.append(f"  [FAIL exec] {c.id}: {ex.details}")
            continue
        ch = runner.check(spec)
        verdict = "R OK" if ch.ok else f"R FAIL ({ch.details})"
        lines.append(f"  [{verdict}] {c.id} (E={e:.2f})")
        if ch.ok and not only:
            lines.append("  -> first passing card reached, stopping the sweep.")
            break
    return "\n".join(lines)


def cmd_audit(spec) -> str:
    lines = ["Audit: cards whose objects may not contribute to R:"]
    for c in spec.cards:
        unused = [o for o in c.objects if all(o not in s for s in c.connection)]
        if unused:
            lines.append(f"  [warn] {c.id}: objects not present in connection: {unused}")
    if not any("[warn]" in l for l in lines):
        lines.append("  all objects contribute; no ballast found")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="tocr")
    ap.add_argument("command", choices=["rank", "crossover", "run", "audit"])
    ap.add_argument("spec")
    ap.add_argument("--n", type=float, default=1.0)
    ap.add_argument("--card", default=None)
    args = ap.parse_args(argv)
    spec = load_spec(args.spec)
    out = {"rank": lambda: cmd_rank(spec, args.n),
           "crossover": lambda: cmd_crossover(spec),
           "run": lambda: cmd_run(spec, args.card),
           "audit": lambda: cmd_audit(spec)}[args.command]()
    print(out)
    return 0

if __name__ == "__main__":
    main()

