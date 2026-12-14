"""MCP-сервер: тула search / read_note / write_note над vault_index."""
import argparse, asyncio, re

from fastmcp import FastMCP, Client
from vault_index import VaultIndex

MAX_NOTE = 2000   # символов в отчёте read_note

mcp = FastMCP("obsidian-kb")
INDEX: VaultIndex
OUT_DIR = None  # выходное хранилище для write_note

@mcp.tool
def search(query: str, top_k: int = 8) -> str:
    """Поиск по базе знаний. Возвращает пути, скор и первые строки заметок."""
    hits = INDEX.search(query, top_k)
    if not hits:
        return "Ничего не найдено."
    return "\n".join(f"{h['path']} (score={h['score']:.0f})\n  {h['snippet']}"
                     for h in hits)


@mcp.tool
def read_note(path: str) -> str:
    """Полный текст заметки по относительному пути из search()."""
    note = INDEX.notes.get(path)
    if not note:
        return f"Заметка не найдена: {path}"
    text = "\n".join(note.lines)
    if len(text) > MAX_NOTE:
        text = text[:MAX_NOTE] + \
            f"\n... (note truncated, {len(text)} chars total)"
    return text


@mcp.tool
def write_note(title: str, body: str, source: str = "", tags: str = "") -> str:
    """Пишет конспект в выходной vault. tags — через запятую, source — исходная заметка."""
    if OUT_DIR is None:
        return "error: no output vault — start the server with --out <dir>"
    slug = re.sub(r"[^\w-]+", "-", title.strip().lower()).strip("-")
    path = OUT_DIR / f"{slug}.md"
    if path.exists():
        return f"Отказ: {path.name} уже существует."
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
    return f"Записано: {path.name}"


def main():
    global INDEX, OUT_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", default=None, help="выходной vault для write_note")
    ap.add_argument("--test", default=None, metavar="QUERY",
                    help="не запускать сервер, а протестировать тула запросом")
    args = ap.parse_args()
    INDEX = VaultIndex(args.root)
    INDEX.scan()
    OUT_DIR = __import__("pathlib").Path(args.out) if args.out else None

    if args.test:  # шаг 3: проверка тулов без py-harness
        async def run():
            async with Client(mcp) as c:
                tools = await c.list_tools()
                print("Тулы:", [t.name for t in tools])
                print(await c.call_tool("search", {"query": args.test}))
        asyncio.run(run())
    else:
        mcp.run()  # stdio — это подключение для py-harness


if __name__ == "__main__":
    main()
