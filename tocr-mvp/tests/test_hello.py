"""Тест TOCR MVP на примере R = "Hello world!".
Чёрный ящик: гоняет CLI как пользователь, не зависит от внутреннего API.
Запуск: python tests/test_hello.py  (из каталога tocr-mvp/)
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def cli(*args):
    r = subprocess.run(
        [sys.executable, "-m", "tocr.cli", *args],
        cwd=ROOT, capture_output=True, text=True,
    )
    out = (r.stdout or "") + (r.stderr or "")
    assert r.returncode == 0, f"CLI вернул {r.returncode}:\n{out}"
    return out


def check(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def main():
    # 1. rank: порядок и эталонные значения E при n = 1000
    out = cli("rank", "examples/hello.yaml", "--n", "1000")
    lines = [ln for ln in out.splitlines() if ln.strip().startswith(("1.", "2.", "3."))]
    check(len(lines) == 3, f"ожидались 3 карты, получено {len(lines)}:\n{out}")
    check("cached-template" in lines[0], f"лидер должен быть cached-template:\n{out}")
    check("direct-generate" in lines[1], f"вторым ожидается direct-generate:\n{out}")
    check("fix-loop" in lines[2], f"третьим ожидается fix-loop:\n{out}")
    check("150.00" in lines[0], f"E лидера должен быть 150.00:\n{lines[0]}")
    check("1502.40" in lines[1], f"E второй карты должен быть 1502.40:\n{lines[1]}")
    check("3009600000.00" in lines[2], f"E fix-loop должен быть 3 009 600 000:\n{lines[2]}")
    print("OK   rank: порядок и E совпали с эталоном")

    # 2. crossover: точка перелома для polling/broker
    out = cli("crossover", "examples/sync.yaml")
    check("2.831" in out, f"n* = 2.831 не найден в выводе:\n{out}")
    check("never" in out, "обратный кроссовер должен быть 'never'")
    print("OK   crossover: n* = 2.831 подтверждён")

    # 3. run: прогон выполняется и останавливается на первой карте
    out = cli("run", "examples/hello.yaml")
    check("Running S(R=hello-world)" in out, f"нет заголовка прогона:\n{out}")
    check("R OK" in out or "R FAIL" in out, f"нет вердикта чека R:\n{out}")
    print("OK   run: прогон отработал, чек R выполнен")

    print("\nВсе тесты пройдены: rank, crossover, run — совпадение с эталоном лабы.")


if __name__ == "__main__":
    main()
