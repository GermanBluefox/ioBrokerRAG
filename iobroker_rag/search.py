"""Hybrid retrieval: vectors + BM25, Reciprocal Rank Fusion, optional reranking."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

RRF_K = 60
CANDIDATES = 50
RERANK_POOL = int(os.environ.get("IOB_RAG_RERANK_POOL", "24"))
CORE_BOOST = float(os.environ.get("IOB_RAG_CORE_BOOST", "2"))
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


def core_penalty(question: str, kind: str, path: str, repo: str = "", topic: str = "adapter",
                 rank_down: frozenset[str] = frozenset()) -> float:
    """General questions drown in the READMEs of 800 adapters and in source code. A named adapter is not penalized.
    rank_down: repositories treated like an adapter README in the general search ('rank_down' in sources.json)."""
    if repo in rank_down:
        name = repo.split("/")[-1].lower().removeprefix("iobroker.")
        return 0.0 if named(name, question) else CORE_BOOST
    adapter = adapter_of(repo, path, topic)
    if adapter:
        return 0.0 if named(adapter, question) else CORE_BOOST
    return CORE_BOOST if kind == "code" else 0.0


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
    def __init__(self, index, embedder, reranker=None, rank_down: frozenset[str] = frozenset()):
        self.index, self.embedder, self.reranker, self.rank_down = index, embedder, reranker, rank_down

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
                                                                  rows[i]["repo"], topic_of(rows[i]), self.rank_down))
                      for i, value in zip(pool, raw)}
            ranked = sorted(pool, key=lambda i: -scores[i])
        top = ranked[:top_k]
        similarity = self.index.similarity(vector, top) if hasattr(self.index, "similarity") else {}
        return [Hit(rows[i]["repo"], rows[i]["path"], rows[i]["heading"], rows[i]["text"], rows[i]["kind"],
                    rows[i]["language"], rows[i]["license"], rows[i]["commit_sha"], float(scores[i]),
                    float(similarity.get(i, 0.0)), topic_of(rows[i])) for i in top]
