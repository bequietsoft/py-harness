"""LSP-сервер для vault: definition/references/symbols/completion для .md."""
import argparse
import pathlib
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

def _uri_path(uri: str) -> pathlib.Path:
    return pathlib.Path(url2pathname(unquote(urlparse(uri).path)))


from lsprotocol import types
from pygls.server import LanguageServer

from vault_index import VaultIndex

server = LanguageServer(
    "vault-lsp", "0.1.0",
    completion_options=types.CompletionOptions(trigger_characters=["[", ":"]),
)
INDEX: VaultIndex  # задаётся в main()


def _rel(uri: str) -> str | None:
    try:
        return INDEX._rel(_uri_path(uri))
    except ValueError:
        return None   # файл вне vault — не наша забота, а не крэш сервера


def _loc(rel: str, line: int = 0) -> types.Location:
    path = INDEX.root / rel
    return types.Location(
        uri=path.as_uri(),
        range=types.Range(types.Position(line, 0), types.Position(line, 0)),
    )


@server.feature(types.TEXT_DOCUMENT_DOCUMENT_SYMBOL)
def document_symbols(ls, params):
    note = INDEX.notes.get(_rel(params.text_document.uri))
    if not note:
        return []
    out = []
    for level, line, title in note.headings:
        r = types.Range(types.Position(line, 0), types.Position(line, len(title) + level))
        out.append(types.DocumentSymbol(
            name=title, kind=types.SymbolKind.Struct, range=r, selection_range=r))
    return out


@server.feature(types.WORKSPACE_SYMBOL)
def workspace_symbols(ls, params):
    q = params.query.lower()
    out = []
    for note in INDEX.notes.values():
        if q in note.title.lower():
            out.append(types.WorkspaceSymbol(
                name=note.title, kind=types.SymbolKind.File, location=_loc(note.path)))
    return out[:50]


@server.feature(types.TEXT_DOCUMENT_DEFINITION)
def definition(ls, params):
    note = INDEX.notes.get(_rel(params.text_document.uri))
    if not note:
        return None
    pos = params.position
    target = INDEX.link_under_cursor(note, pos.line, pos.character)
    if target and (found := INDEX.find_note(target)):
        return [_loc(found.path)]
    word = INDEX.word_under_cursor(note, pos.line, pos.character)
    if word and (found := INDEX.find_note(word)):
        return [_loc(found.path)]
    return None


@server.feature(types.TEXT_DOCUMENT_REFERENCES)
def references(ls, params):
    note = INDEX.notes.get(_rel(params.text_document.uri))
    if not note:
        return []
    term = INDEX.link_under_cursor(note, params.position.line, params.position.character)
    term = term or INDEX.word_under_cursor(note, params.position.line, params.position.character)
    if not term:
        return []
    return [_loc(rel, line) for rel, line, _ in INDEX.references(term)[:100]]


@server.feature(types.TEXT_DOCUMENT_COMPLETION)
def completion(ls, params):
    text = INDEX.notes.get(_rel(params.text_document.uri))
    if not text:
        return types.CompletionList(items=[])
    line = text.lines[params.position.line][:params.position.character] if params.position.line < len(text.lines) else ""
    if "[[" in line:  # автодополнение имён заметок
        return types.CompletionList(items=[
            types.CompletionItem(label=note.title)
            for note in INDEX.notes.values()][:100])
    return types.CompletionList(items=[])


@server.feature(types.TEXT_DOCUMENT_DID_SAVE)
def did_save(ls, params):
    INDEX.rescan_file(str(_uri_path(params.text_document.uri)))

def main():
    global INDEX
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="путь к vault")
    args = ap.parse_args()
    INDEX = VaultIndex(args.root)
    INDEX.scan()
    server.start_io()


if __name__ == "__main__":
    main()
