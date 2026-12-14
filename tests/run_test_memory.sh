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

echo "== LSP =="
echo "проверяется в редакторе (nvim/VS Code): definition по [[ссылке]], references по термину"

