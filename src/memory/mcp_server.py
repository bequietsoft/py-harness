"""MCP-сервер: тула search / read_note / write_note над vault_index."""
import argparse
import asyncio
import re

from fastmcp import FastMCP, Client
from vault_index import VaultIndex

MAX_NOTE_CHARS = 1024  # символов в отчёте read_note
LAST_HITS: dict[str, str] = {}  # "1" -> путь заметки из последнего search
_LAST_READ: str | None = None   # путь последней прочитанной заметки
FILE_HINT_RE = re.compile(r"\.\w{1,5}\s*$")   # в mcp_server.py
HEAD_RE = re.compile(r"^(#{1,6})\s+(.*)$")
BOLD_RE = re.compile(r"^\*\*_.+_\*\*$")

mcp = FastMCP("obsidian-kb")
INDEX: VaultIndex
OUT_DIR = None  # выходное хранилище для write_note


@mcp.tool
def search(query: str, top_k: int = 8) -> str:
    """Поиск по базе знаний. Возвращает пронумерованные находки:
    [N] имя заметки (score=...). Дальше читайте заметку read_note(N)."""

    # сброс артифактов поиска
    global _LAST_READ
    _LAST_READ = None          
    LAST_HITS.clear()

    # чек на схожесть с файлом (тут спорно- нужно подумать) 
    q = query.strip()
    if FILE_HINT_RE.search(q):
        return (f"error: '{q}' looks like a file name, not a topic — "
                "sandbox files are read with read/list, not search")
    
    hits = INDEX.search(query, top_k)
    if not hits:
        return "error: nothing found"
    LAST_HITS.clear()
    for i, h in enumerate(hits, 1):
        LAST_HITS[str(i)] = h["path"]

    return "\n".join(
        f"[{i}] {h['path']} (score={h['score']:.1f})" for i, h in enumerate(hits, 1))

# read_note helper
def _note_outline(text: str) -> str:
    """Структура заметки деревом. Жирные подзаголовки **_..._**
    считаются детьми последнего markdown-заголовка."""
    items = []
    last_h = None
    for ln in text.splitlines():
        s = ln.strip()
        m = HEAD_RE.match(s)
        if m:
            last_h = len(m.group(1))
            items.append((last_h, m.group(2).strip()))
        elif BOLD_RE.match(s):
            items.append(((last_h or 1) + 1, s.strip("*_ ")))
    if not items:
        return "(no headings)"

    def has_next_sibling(i):
        lvl = items[i][0]
        for l, _ in items[i + 1:]:
            if l <= lvl:
                return l == lvl
        return False

    base = min(lvl for lvl, _ in items) - 1
    lines, ancients = [], []
    for i, (lvl, title) in enumerate(items):
        depth = min(lvl - base, len(ancients) + 1)   # не глубже уже увиденного
        prefix = "".join("│   " if s else "    " for s in ancients[:depth - 1])
        prefix += "├── " if has_next_sibling(i) else "└── "
        lines.append(prefix + title)
        ancients = ancients[:depth - 1] + [has_next_sibling(i)]
    return "\n".join(lines)

@mcp.tool
def read_note(path: str) -> str:
    """Текст заметки по номеру из последнего search(), например path="1".
    Допустимы номер, точное имя файла или точный путь."""
    # извлечение заметки из найденного списка заметок
    key = path.strip().strip('"')
    if key in LAST_HITS:
        path = LAST_HITS[key]
    note = INDEX.notes.get(path) or INDEX.find_note(path)   # только точные совпадения
    if not note:
        return (f"error: note '{path}' not found — "
                "call search and use the number in brackets")
    
    # запрет чтения повторно 
    global _LAST_READ
    if note.path == _LAST_READ:
        # return ("note: same note as the previous read_note — its text is "
        #         "still in the conversation above; use it, or search for "
        #         "a different note")
        return (f"note: same as the previous read_note (re-shown for context; "
                f"first {MAX_NOTE_CHARS // 2} chars):\n{text[:MAX_NOTE_CHARS // 2]}")
    _LAST_READ = note.path
    
    text = "\n".join(note.lines)

    if len(text) > MAX_NOTE_CHARS:
        tail = text[MAX_NOTE_CHARS:]
        ol = _note_outline(tail).splitlines()
        if len(ol) > 25:
            ol = ol[:25] + [f"... (+{len(ol) - 25} headings)"]
        outline = "\n".join(ol)
        return (f"{text[:MAX_NOTE_CHARS]}\n"
                        f"... (note truncated, {len(text)} chars total)\n"
                        f"outline of the remaining part:\n{outline}")
    return text


@mcp.tool
def write_note(title: str, body: str, source: str = "", tags: str = "") -> str:
    """Пишет конспект в выходной vault. tags — через запятую, source — исходная заметка."""
    if OUT_DIR is None:
        return "error: no output vault — start the server with --out <dir>"
    slug = re.sub(r"[^\w-]+", "-", title.strip().lower()).strip("-")
    path = OUT_DIR / f"{slug}.md"
    if path.exists():
        return f"error: note '{path.name}' exist"
    fm = ["---"]
    if tags: fm.append(f"tags: [{', '.join(t.strip() for t in tags.split(','))}]")
    if source: fm.append(f'source: "[[{source}]]"')
    fm.append("---")
    path.write_text("\n".join(fm) + f"\n\n# {title}\n\n{body}\n", encoding="utf-8")
    try:
        INDEX.rescan_file(str(path))
    except ValueError:
        print(f"error: write_note rescan_file({str(path)})")
        pass  # OUT_DIR вне корня — write'ы в search попадать и не должны
    return f"write_note: '{path.name}'"


def main():
    global INDEX, OUT_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", default=None, help="exit vault for write_note")
    ap.add_argument("--test", default=None, metavar="QUERY",
                    help="test tool without server run")
    args = ap.parse_args()
    INDEX = VaultIndex(args.root)
    INDEX.scan()
    OUT_DIR = __import__("pathlib").Path(args.out) if args.out else None

    if args.test:  # шаг 3: проверка тулов без py-harness
        async def run():
            async with Client(mcp) as c:
                tools = await c.list_tools()
                print("Тулы:", [t.name for t in tools])
                r = await c.call_tool("search", {"query": args.test})
                print(getattr(r, "data", None) or r)

        asyncio.run(run())
    else:
        mcp.run()  # stdio — это подключение для py-harness


if __name__ == "__main__":
    main()
