"""Dependency-free BM25 retrieval over markdown runbooks.

Good enough for hundreds of runbooks with zero infrastructure. Swap for pgvector/OpenSearch
hybrid search behind the same `search()` interface when the corpus grows.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

_TOKEN = re.compile(r"[a-z0-9][a-z0-9_\-\.]*")
_STOP_WORDS = (
    "a an and are as at be by for from has have how i in is it its of on or that the this to was "
    "what when where which why with you your my we our can do does"
)
_STOP = set(_STOP_WORDS.split())


def tokenize(text: str) -> list[str]:
    return [t.strip(".-") for t in _TOKEN.findall(text.lower()) if t not in _STOP and len(t) > 1]


@dataclass
class Chunk:
    source: str
    heading: str
    text: str


class KnowledgeBase:
    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.chunks: list[Chunk] = []
        self._tf: list[Counter[str]] = []
        self._df: Counter[str] = Counter()
        self._avgdl = 0.0

    @classmethod
    def from_directory(cls, path: str | Path) -> KnowledgeBase:
        kb = cls()
        root = Path(path)
        if root.is_dir():
            for file in sorted(root.rglob("*.md")):
                kb.add_markdown(file.read_text(encoding="utf-8"), source=file.relative_to(root).as_posix())
        kb.build()
        return kb

    def add_markdown(self, text: str, source: str) -> None:
        heading, buf = source, []
        for line in text.splitlines():
            if line.startswith("#"):
                if "".join(buf).strip():
                    self.chunks.append(Chunk(source, heading, "\n".join(buf).strip()))
                heading, buf = line.lstrip("#").strip(), []
            else:
                buf.append(line)
        if "".join(buf).strip():
            self.chunks.append(Chunk(source, heading, "\n".join(buf).strip()))

    def build(self) -> None:
        self._tf = [Counter(tokenize(f"{c.heading} {c.heading} {c.text}")) for c in self.chunks]
        self._df = Counter()
        for tf in self._tf:
            self._df.update(tf.keys())
        total = sum(sum(tf.values()) for tf in self._tf)
        self._avgdl = total / len(self._tf) if self._tf else 0.0

    def search(self, query: str, k: int = 4) -> list[tuple[Chunk, float]]:
        terms = tokenize(query)
        n = len(self.chunks)
        if not n or not terms:
            return []
        scores: list[tuple[int, float]] = []
        for i, tf in enumerate(self._tf):
            dl = sum(tf.values()) or 1
            score = 0.0
            for term in terms:
                f = tf.get(term, 0)
                if not f:
                    continue
                idf = math.log(1 + (n - self._df[term] + 0.5) / (self._df[term] + 0.5))
                score += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self._avgdl))
            if score > 0:
                scores.append((i, score))
        scores.sort(key=lambda s: s[1], reverse=True)
        return [(self.chunks[i], s) for i, s in scores[:k]]
