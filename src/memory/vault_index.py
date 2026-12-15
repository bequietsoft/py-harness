"""Индекс vault: разбор .md на заголовки, [[линки]] и термины."""
from __future__ import annotations

# import hashlib
import math
import re
from collections import Counter
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path


HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
LINK_RE = re.compile(r"\[\[([^\]#|]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
WORD_RE = re.compile(r"\w{3,}", re.UNICODE)
TOKEN_RE = re.compile(r"[а-яёa-z0-9]+")

K1, B = 1.2, 0.75 # константы BM25, менять не нужно

@dataclass
class Note:
    path: str # относительный путь
    title: str = ""
    lines: list[str] = field(default_factory=list)
    headings: list[tuple[int, int, str]] = field(default_factory=list)  # (level, line, title)
    links: list[tuple[int, int, str]] = field(default_factory=list)     # (line, col, target)
    terms: set[str] = field(default_factory=set)


class VaultIndex:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.notes = {}
        self.by_title: dict[str, str] = {} # lower title -> relpath
        self.term_index: dict[str, set[str]] = defaultdict(set)

    def scan(self) -> int:
        for p in sorted(self.root.rglob("*.md")):
            self._index_file(p)
        return len(self.notes)

    def rescan_file(self, abs_path: str) -> None:
        p = Path(abs_path).resolve()
        if p.suffix != ".md" or not p.exists():
            return
        old = self.notes.pop(self._rel(p), None)
        
        if old:
            for t in old.terms:
                if t in self.term_index:
                    self.term_index[t].discard(old.path)
                    if not self.term_index[t]:
                        del self.term_index[t]

        self._index_file(p)
        self._tf = None # набор заметок изменился — кэш BM25 устарел

    # ---------- разбор ----------

    def _rel(self, p: Path) -> str:
        return p.relative_to(self.root).as_posix()

    def _index_file(self, p: Path) -> None:
        note = Note(path=self._rel(p), title=p.stem)
        try:
            note.lines = p.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            return
        for i, line in enumerate(note.lines):
            if m := HEADING_RE.match(line):
                note.headings.append((len(m.group(1)), i, m.group(2)))
            for m in LINK_RE.finditer(line):
                note.links.append((i, m.start(1), m.group(1).strip()))
            note.terms.update(w.lower() for w in WORD_RE.findall(line))
        self.notes[note.path] = note
        self.by_title.setdefault(note.title.lower(), note.path)
        for h in note.headings:
            self.by_title.setdefault(h[2].lower(), note.path)
        for t in note.terms:
            self.term_index[t].add(note.path)

    # ---------- запросы ----------

    def find_note(self, name: str) -> Note | None:
        """Поиск заметки по имени файла или заголовку (без учёта регистра)."""
        rel = self.by_title.get(name.strip().lower())
        return self.notes.get(rel) if rel else None

    def word_under_cursor(self, note: Note, line: int, col: int) -> str:
        if not (0 <= line < len(note.lines)):
            return ""
        for m in WORD_RE.finditer(note.lines[line]):
            if m.start() <= col <= m.end():
                return m.group(0).lower()
        return ""

    def link_under_cursor(self, note: Note, line: int, col: int) -> str | None:
        for l, c, target in note.links:
            if l == line and c <= col <= c + len(target) + 2:
                return target
        return None

    def references(self, term: str) -> list[tuple[str, int, int]]:
        """Все вхождения слова по всем заметкам: (path, line, col)."""
        term, out = term.lower(), []
        for note in self.notes.values():
            for i, line in enumerate(note.lines):
                for m in re.finditer(rf"\b{re.escape(term)}\b", line, re.IGNORECASE):
                    out.append((note.path, i, m.start()))
        return out

    def lexical_search(self, query: str, top_k: int = 8) -> list[dict]:
        """Каскадный скоринг: точное имя > целое слово > префикс термина."""
        terms = [w.lower() for w in WORD_RE.findall(query)]
        scores: dict[str, float] = defaultdict(float)
        for t in terms:
            if t in self.by_title:
                scores[self.by_title[t]] += 10.0
        for t in terms:
            for rel in self.term_index.get(t, ()):
                scores[rel] += 2.0
            # префиксное совпадение: 'конструктор' находит 'конструктора'
            if len(t) >= 5:
                for w, rels in self.term_index.items():
                    if w.startswith(t) and w != t:
                        for rel in rels:
                            scores[rel] += 1.0
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:top_k]
        results = []
        for rel, score in ranked:
            note = self.notes[rel]
            snippet = next((l for l in note.lines if any(t in l.lower() for t in terms)),
                           note.lines[0] if note.lines else "")
            results.append({"path": rel, "score": score, "snippet": snippet[:200]})
        return results

    def search(self, query: str, top_k: int = 8) -> list[dict]:
        """BM25-поиск: редкие слова весят больше обычных."""
        qterms = [t for t in TOKEN_RE.findall(query.lower()) if len(t) > 1]
        if not qterms:
            return []

        if not getattr(self, "_tf", None):      # первый вызов — строим кэш
            self._tf, self._len = {}, {}
            for path, note in self.notes.items():
                counts = Counter(TOKEN_RE.findall(" ".join(note.lines).lower()))
                self._tf[path] = counts
                self._len[path] = sum(counts.values())

        N = len(self.notes)
        avgdl = (sum(self._len.values()) / N) or 1
        # сколько заметок содержат каждое слово запроса
        dfs = {t: sum(1 for c in self._tf.values() if t in c) for t in qterms}

        hits = []
        for path in self.notes:
            score = 0.0
            for t in qterms:
                tf = self._tf[path].get(t, 0)
                if not tf:
                    continue
                idf = math.log((N - dfs[t] + 0.5) / (dfs[t] + 0.5) + 1.0)
                score += idf * tf * (K1 + 1) / (
                    tf + K1 * (1 - B + B * self._len[path] / avgdl))
            if score:
                # первая строка заметки, где есть хоть одно слово запроса
                snippet = next((ln.strip()[:80] for ln in self.notes[path].lines
                                if any(t in ln.lower() for t in qterms)), "")
                hits.append({"path": path, "score": score, "snippet": snippet})
        hits.sort(key=lambda h: -h["score"])
        return hits[:top_k]
