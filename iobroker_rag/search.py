"""Hybrid retrieval: vectors + BM25, Reciprocal Rank Fusion, optional reranking."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

RRF_K = 60
CANDIDATES = 50
RERANK_POOL = int(os.environ.get("IOB_RAG_RERANK_POOL", "24"))
CORE_BOOST = float(os.environ.get("IOB_RAG_CORE_BOOST", "2"))
# Manuals of the generated adapters (about 900, some with dozens of pages in several languages) and rank_down
# repositories: a general question that does not name them rarely wants them, but a long manual about the same words
# outscores the core documentation in the reranker. Core adapters (sources.json, topic "adapter": javascript, admin,
# ...) keep CORE_BOOST: questions about scripts or the admin rarely name them.
ADAPTER_PENALTY = float(os.environ.get("IOB_RAG_ADAPTER_PENALTY", "5"))
DOC_LANGUAGE = re.compile(r"(^|/)docs/(?:en|de|ru|pt|nl|fr|it|es|pl|uk|zh-cn)/")
ADAPTER_PATH = re.compile(r"adapterref/iobroker\.([^/]+)/", re.I)
ADAPTER_REPO = re.compile(r"/iobroker\.([^/]+)$", re.I)


def fuse(rankings: list[list[int]], k: int = RRF_K) -> list[int]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank + 1)
    return sorted(scores, key=lambda i: (-scores[i], i))


def diversify(ids: list[int], key, per_file: int = 2) -> list[int]:
    """At most per_file chunks per file first; the same text often exists several times."""
    seen: dict[str, int] = {}
    head, tail = [], []
    for i in ids:
        k = key(i)
        seen[k] = seen.get(k, 0) + 1
        (head if seen[k] <= per_file else tail).append(i)
    return head + tail


def adapter_of(repo: str, path: str, topic: str = "adapter") -> str | None:
    """Adapter name for a chunk: from the adapterref path in ioBroker.docs, or from the repository name when the
    chunk is adapter documentation (topic 'adapter'). ioBroker.docs, ioBroker.js-controller or ioBroker.example are
    named like adapters but are not adapter documentation."""
    match = ADAPTER_PATH.search(path) or (ADAPTER_REPO.search(repo) if topic == "adapter" else None)
    return match.group(1).lower() if match else None


def named(name: str, question: str) -> bool:
    return name.replace("-", " ") in question.lower().replace("-", " ")


def adapter_or_ranked_down(repo: str, path: str, topic: str, rank_down: frozenset[str]) -> str | None:
    """Adapter whose documentation this is, or the name of a rank_down repository ('rank_down' in sources.json)."""
    if repo in rank_down:
        return repo.split("/")[-1].lower().removeprefix("iobroker.")
    return adapter_of(repo, path, topic)


def core_penalty(question: str, kind: str, path: str, repo: str = "", topic: str = "adapter",
                 rank_down: frozenset[str] = frozenset(), core: frozenset[str] = frozenset()) -> float:
    """General questions drown in the manuals of 900 adapters and in source code. A named adapter is not penalized,
    a core adapter (core: their names) and source code lose CORE_BOOST, any other adapter ADAPTER_PENALTY."""
    adapter = adapter_or_ranked_down(repo, path, topic, rank_down)
    if adapter:
        if named(adapter, question):
            return 0.0
        return CORE_BOOST if adapter in core else ADAPTER_PENALTY
    return CORE_BOOST if kind == "code" else 0.0


def one_per_adapter(ids: list[int], adapter) -> list[int]:
    """The first chunk of each adapter stays, the others go behind all results: the manual of one adapter that the
    question does not name must not fill the answer. adapter(i): its name, or None for everything else."""
    seen: set[str] = set()
    head, tail = [], []
    for i in ids:
        name = adapter(i)
        (tail if name in seen else head).append(i)
        if name:
            seen.add(name)
    return head + tail


def translations_last(ids: list[int], source) -> list[int]:
    """The same page in another language (docs/en/x.md, docs/de/x.md) adds nothing to an answer: it goes behind the
    other results. source(i): (repo, path)."""
    first: dict[tuple[str, str], str] = {}
    head, tail = [], []
    for i in ids:
        repo, path = source(i)
        page = (repo, DOC_LANGUAGE.sub(r"\1docs/*/", path))
        (head if first.setdefault(page, path) == path else tail).append(i)
    return head + tail


@dataclass
class Hit:
    repo: str
    path: str
    heading: str
    text: str
    kind: str
    language: str
    license: str
    commit: str
    score: float
    relevance: float = 0.0
    topic: str = "docs"


def topic_of(row) -> str:
    """Rows of an index built before topics existed have none. Then every repository named like an adapter counts
    as one, as before, so the general ranking does not change until the next build."""
    topic = row.get("topic")
    if topic:
        return topic
    return "adapter" if ADAPTER_REPO.search(row["repo"]) else "docs"


class Searcher:
    def __init__(self, index, embedder, reranker=None, rank_down: frozenset[str] = frozenset(),
                 core: frozenset[str] = frozenset()):
        self.index, self.embedder, self.reranker, self.rank_down, self.core = index, embedder, reranker, rank_down, core

    def search(self, question: str, top_k: int = 5, rerank: bool = True, topics=None) -> list[Hit]:
        """topics: only chunks of these topics, without the penalty for code and adapter READMEs, which exists
        to keep them out of general answers. None searches everything."""
        vector = self.embedder.encode([question])[0]
        if topics:
            ranked = fuse([self.index.dense(vector, CANDIDATES, topics), self.index.keyword(question, CANDIDATES, topics)])
        else:
            ranked = fuse([self.index.dense(vector, CANDIDATES), self.index.keyword(question, CANDIDATES)])
        rows = self.index.fetch(ranked[:CANDIDATES * 2])
        ranked = diversify([i for i in ranked if i in rows], lambda i: f"{rows[i]['repo']}/{rows[i]['path']}")
        scores = {i: 1.0 / (RRF_K + n + 1) for n, i in enumerate(ranked)}
        if rerank and self.reranker is not None:
            pool = ranked[:RERANK_POOL]
            texts = [f"{rows[i]['heading']}\n{rows[i]['text']}" for i in pool]
            raw = self.reranker.score(question, texts)
            scores = {i: value - (0.0 if topics else core_penalty(question, rows[i]["kind"], rows[i]["path"],
                                                                  rows[i]["repo"], topic_of(rows[i]), self.rank_down,
                                                                  self.core))
                      for i, value in zip(pool, raw)}
            ranked = sorted(pool, key=lambda i: -scores[i])
            if not topics:
                ranked = one_per_adapter(ranked, lambda i: self.unnamed_adapter(question, rows[i]))
        ranked = translations_last(ranked, lambda i: (rows[i]["repo"], rows[i]["path"]))
        top = ranked[:top_k]
        similarity = self.index.similarity(vector, top) if hasattr(self.index, "similarity") else {}
        return [Hit(rows[i]["repo"], rows[i]["path"], rows[i]["heading"], rows[i]["text"], rows[i]["kind"],
                    rows[i]["language"], rows[i]["license"], rows[i]["commit_sha"], float(scores[i]),
                    float(similarity.get(i, 0.0)), topic_of(rows[i])) for i in top]

    def unnamed_adapter(self, question: str, row) -> str | None:
        """Name of the adapter (not a core one) whose documentation the row is, if the question does not name it."""
        name = adapter_or_ranked_down(row["repo"], row["path"], topic_of(row), self.rank_down)
        return name if name and name not in self.core and not named(name, question) else None
