#!/usr/bin/env bash
set -e

cd "$(dirname "$0")/.." || exit 1
export PYTHONUNBUFFERED=1
export PYTHONPATH=src/memory

# конвертация POSIX-пути Git Bash в Windows-путь (cygpath -m: D:/...)
if [ -n "$1" ]; then
    VAULT=$(cygpath -m "$1")
else
    VAULT=$(cygpath -m "$PWD/vaults/test")
fi

echo "== index =="
python -c "from vault_index import VaultIndex; print('notes:', VaultIndex('$VAULT').scan())"

echo "== search unit-check =="
python -c "
from vault_index import VaultIndex
i = VaultIndex('$VAULT'); i.scan()
r = i.search('конструктор')
assert r, 'search(конструктор) вернул пусто — префиксный поиск не работает'
print('search ok:', r[0]['path'])
r2 = i.search('список инициализации конструктора')
print('search ok:', r2[0]['path'])
r3 = i.search('глокая куздра')
assert not r3, 'мусорный запрос не должен находить заметки'
print('noise-filter ok')
"

echo "== MCP (tools) =="
python src/memory/mcp_server.py --root "$VAULT" --test "конструктор"



echo "== read_note ref-check (MCP) =="
VAULT="$VAULT" python - <<'EOF'
import asyncio, os
from vault_index import VaultIndex
import mcp_server as ms
from fastmcp import Client

ms.INDEX = VaultIndex(os.environ["VAULT"])
ms.INDEX.scan()

def text(r):
    return r if isinstance(r, str) else getattr(r, "data", None) or str(r)

async def run():
    async with Client(ms.mcp) as c:
        # 1. search возвращает нумерованные находки
        s = text(await c.call_tool("search", {"query": "типы данных"}))
        assert "[1]" in s, f"search без нумерации: {s[:80]!r}"
        print("search ok:", [l for l in s.splitlines() if "[1]" in l][0][:90])

        # 2. read_note("1") отдаёт реальный текст заметки, а не ошибку
        rn = text(await c.call_tool("read_note", {"path": "1"}))
        assert "not found" not in rn.lower(), f"read_note(1): {rn[:80]!r}"
        print(f"read_note(1) ok: {len(rn)} chars")

        # 3. повторный search обновляет привязку номеров (LAST_HITS.clear)
        s2 = text(await c.call_tool("search", {"query": "динамическая память"}))
        rn2 = text(await c.call_tool("read_note", {"path": "1"}))
        assert "not found" not in rn2.lower(), f"read_note(1) после rescan: {rn2[:80]!r}"
        print("read_note(1) после нового search ok: LAST_HITS обновился")

        # 4. выдуманное имя (ровно ошибка модели из живого прогона) — не находит
        bad = text(await c.call_tool("read_note",
                                     {"path": "Modell Daten und Schema Daten.md"}))
        assert "not found" in bad.lower(), f"мусорный ref не отклонён: {bad[:80]!r}"
        assert "search" in bad.lower(), f"в ошибке нет подсказки: {bad[:80]!r}"
        print("read_note miss ok: ошибка ведёт модель обратно к search")

asyncio.run(run())
EOF



echo "== LSP =="
echo "проверяется в редакторе (nvim/VS Code): definition по [[ссылке]], references по термину"

