"""Topics: per-entry suffixes and excludes, topic of a chunk, topic filter in the index, penalty only for adapters."""
import json
import sqlite3
import subprocess
from pathlib import Path

import numpy as np
import pytest

from iobroker_rag import build, search, sources, store

ROOT = Path(__file__).resolve().parent.parent


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def test_topic_of_prefers_the_longest_path_and_defaults_by_origin():
    entry = {"repo": "ioBroker/ioBroker.docs", "topic_paths": {"docs/en/dev/": "dev", "docs/en/dev/old/": "docs"}}
    assert sources.topic_of(entry, "docs/en/dev/adapterdev.md") == "dev"
    assert sources.topic_of(entry, "docs/en/dev/old/x.md") == "docs"
    assert sources.topic_of(entry, "docs/en/basics/x.md") == "docs"
    assert sources.topic_of({"repo": "a/ioBroker.x", "generated": True}, "README.md") == "adapter"
    assert sources.topic_of({"repo": "ioBroker/testing", "topic": "dev"}, "README.md") == "dev"


def test_validate_entry_rejects_unknown_topics_and_suffixes():
    with pytest.raises(ValueError, match="unknown topic"):
        sources.validate_entry({"repo": "r", "topic": "devs"})
    with pytest.raises(ValueError, match="unknown topic"):
        sources.validate_entry({"repo": "r", "topic_paths": {"x/": "knowledge"}})
    with pytest.raises(ValueError, match="dot"):
        sources.validate_entry({"repo": "r", "suffixes": ["md"]})
    sources.validate_entry({"repo": "r", "topic": "dev", "suffixes": [".yml"]})


def test_sources_json_is_valid_and_marks_the_developer_sources():
    config = sources.load_config(ROOT / "sources.json")
    by_repo = {r["repo"]: r for r in config["repos"]}
    for repo in ("ioBroker/create-adapter", "ioBroker/ioBroker.example", "ioBroker/testing", "ioBroker/adapter-core"):
        assert sources.topic_of(by_repo[repo], "README.md") == "dev", repo
    assert "templates/" in by_repo["ioBroker/create-adapter"]["include"]
    assert sources.topic_of(by_repo["ioBroker/ioBroker.docs"], "docs/de/dev/adapterdev.md") == "dev"
    assert sources.topic_of(by_repo["ioBroker/ioBroker.docs"], "docs/de/basics/backup.md") == "docs"
    assert sources.topic_of(by_repo["ioBroker/ioBroker.admin"], "packages/jsonConfig/README.md") == "dev"
    knowledge = by_repo["ioBroker/ai-knowledge"]
    assert knowledge["community"] and sources.topic_of(knowledge, "knowledge/dev/x.md") == "dev"
    assert sources.topic_of(knowledge, "knowledge/user/x.md") == "docs"


def test_entry_excludes_are_path_patterns():
    config = {"exclude_files": [], "exclude_dirs": ["node_modules"]}
    entry = {"exclude": ["*/i18n/*", "*/.github/ISSUE_TEMPLATE/*"]}
    assert sources.is_excluded("JavaScript/admin/i18n/de.json", config, entry)
    assert sources.is_excluded("TypeScript/.github/ISSUE_TEMPLATE/bug_report.yml", config, entry)
    assert not sources.is_excluded("TypeScript/.github/workflows/test-and-release.yml", config, entry)
    assert not sources.is_excluded("JavaScript/admin/i18n/de.json", config)


def test_iter_files_uses_the_suffixes_excludes_and_topic_of_the_entry(tmp_path):
    repo = tmp_path / "ioBroker.example"
    files = {"README.md": "# Examples", "JavaScript/main.js": "x", "JavaScript/admin/i18n/de.json": "{}",
             "JavaScript/.github/workflows/test-and-release.yml": "on: push", "JavaScript/eslint.config.mjs": "x",
             "JavaScript/src-admin/src/App.jsx": "x", "JavaScript/admin/template.png": "x"}
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init")
    config = {"exclude_files": [], "exclude_dirs": [], "max_file_bytes": 10**6, "languages": ["en"]}
    entry = {"repo": "ioBroker/ioBroker.example", "license": "MIT", "topic": "dev", "include": ["README.md", "JavaScript/"],
             "suffixes": [".md", ".js", ".jsx", ".mjs", ".json", ".yml"], "exclude": ["*/i18n/*"]}
    found = {f.path: (f.kind, f.topic) for f in sources.iter_files(entry, repo, config)}
    assert set(found) == {"README.md", "JavaScript/main.js", "JavaScript/.github/workflows/test-and-release.yml",
                          "JavaScript/eslint.config.mjs", "JavaScript/src-admin/src/App.jsx"}
    assert found["README.md"] == ("doc", "dev") and found["JavaScript/main.js"] == ("code", "dev")
    default = {f.path for f in sources.iter_files({**entry, "suffixes": sources.TEXT_SUFFIXES}, repo, config)}
    assert default == {"README.md", "JavaScript/main.js"}       # without suffixes: the old set


def make_index(directory: Path, rows: list[tuple[str, str, str, str]], with_topic=True) -> store.Index:
    """rows: (repo, path, kind, topic); vector of row n points into dimension n."""
    directory.mkdir()
    con = sqlite3.connect(directory / "chunks.db")
    if with_topic:
        con.executescript(store.SCHEMA)
    else:
        con.executescript(store.SCHEMA.replace(", topic TEXT NOT NULL DEFAULT 'docs'", ""))
    for n, (repo, path, kind, topic) in enumerate(rows, 1):
        values = [n, repo, path, "c", "MIT", "en", kind, "", f"setState text number {n}"]
        if with_topic:
            con.execute(f"INSERT INTO chunks({store.COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?)", (*values, topic))
        else:
            con.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?)", values)
    con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
    con.execute("INSERT INTO meta VALUES ('dim', ?)", (json.dumps(len(rows)),))
    con.execute("INSERT INTO meta VALUES ('embed_model', '\"fake\"')")
    con.commit()
    con.close()
    np.eye(len(rows), dtype=np.float32).tofile(directory / "vectors.f32")
    np.save(directory / "ids.npy", np.arange(1, len(rows) + 1))
    return store.Index(directory)


ROWS = [("ioBroker/ioBroker.docs", "docs/en/basics/a.md", "doc", "docs"),
        ("ioBroker/ioBroker.example", "TypeScript/src/main.ts", "code", "dev"),
        ("x/ioBroker.shelly", "README.md", "doc", "adapter"),
        ("ioBroker/create-adapter", "templates/AGENTS.raw.md", "doc", "dev")]


def test_index_filters_by_topic(tmp_path):
    index = make_index(tmp_path / "i", ROWS)
    vector = np.asarray([0.9, 0.5, 1.0, 0.1], dtype=np.float32)
    assert index.dense(vector, 10) == [3, 1, 2, 4]
    assert index.dense(vector, 10, ("dev",)) == [2, 4]
    assert index.dense(vector, 1, ("dev",)) == [2]
    assert sorted(index.keyword("setState", 10, ("dev",))) == [2, 4]
    assert sorted(index.keyword("setState", 10)) == [1, 2, 3, 4]
    assert index.topics() == {"docs": 1, "dev": 2, "adapter": 1}
    assert index.fetch([2])[2]["topic"] == "dev"


def test_index_built_before_topics_ignores_the_filter(tmp_path):
    index = make_index(tmp_path / "old", ROWS, with_topic=False)
    vector = np.asarray([0.9, 0.5, 1.0, 0.1], dtype=np.float32)
    assert not index.has_topic and index.topics() == {}
    assert index.dense(vector, 10, ("dev",)) == [3, 1, 2, 4]
    assert len(index.keyword("setState", 10, ("dev",))) == 4
    rows = index.fetch([1, 3])
    assert "topic" not in rows[1]
    assert search.topic_of(rows[1]) == "adapter" and search.topic_of(rows[3]) == "adapter"   # as before: by name
    assert search.topic_of({"repo": "ioBroker/adapter-core"}) == "docs"


def test_core_repositories_named_like_adapters_are_not_penalized(monkeypatch):
    """Before topics, ioBroker.docs counted as adapter 'docs' and lost CORE_BOOST on every general question."""
    monkeypatch.setattr(search, "CORE_BOOST", 2.0)
    monkeypatch.setattr(search, "ADAPTER_PENALTY", 5.0)
    q = "Wie richte ich Backups ein?"
    assert search.core_penalty(q, "doc", "docs/de/basics/backup.md", "ioBroker/ioBroker.docs", "docs") == 0.0
    assert search.core_penalty(q, "doc", "docs/de/basics/backup.md", "ioBroker/ioBroker.docs", "adapter") == 5.0
    assert search.core_penalty(q, "doc", "README.md", "ioBroker/ioBroker.js-controller", "dev") == 0.0
    assert search.core_penalty(q, "code", "TypeScript/src/main.ts", "ioBroker/ioBroker.example", "dev") == 2.0
    assert search.core_penalty(q, "doc", "docs/de/adapterref/iobroker.shelly/README.md", "ioBroker/ioBroker.docs", "docs") == 5.0
    assert search.core_penalty(q, "doc", "README.md", "x/ioBroker.shelly", "adapter") == 5.0
    assert search.adapter_of("ioBroker/ioBroker.example", "README.md", "dev") is None


class Embedder:
    def encode(self, texts):
        return np.asarray([[0.9, 0.5, 1.0, 0.1]], dtype=np.float32)


class Reranker:
    def score(self, question, texts):
        return [1.0] * len(texts)


def test_topic_search_skips_the_penalty_and_general_search_keeps_it(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "CORE_BOOST", 2.0)
    index = make_index(tmp_path / "i", ROWS)
    searcher = search.Searcher(index, Embedder(), Reranker())
    general = searcher.search("Wie richte ich Backups ein?", 4)
    assert [h.path for h in general][:2] == ["docs/en/basics/a.md", "templates/AGENTS.raw.md"]   # code and shelly lose 2
    assert {h.topic for h in general} == {"docs", "dev", "adapter"}
    dev = searcher.search("Wie richte ich Backups ein?", 4, topics=("dev",))
    assert {h.path for h in dev} == {"TypeScript/src/main.ts", "templates/AGENTS.raw.md"}
    assert all(h.score == 1.0 for h in dev)


def test_one_per_adapter_and_translations_last():
    names = {1: None, 2: "wled", 3: "wled", 4: None, 5: "bambulab", 6: "wled"}
    assert search.one_per_adapter([1, 2, 3, 4, 5, 6], names.get) == [1, 2, 4, 5, 3, 6]
    paths = {1: "docs/de/a.md", 2: "docs/en/a.md", 3: "docs/de/b.md", 4: "docs/de/a.md", 5: "docs/zh-cn/a.md"}
    assert search.translations_last([1, 2, 3, 4, 5], lambda i: ("r", paths[i])) == [1, 3, 4, 2, 5]   # 4: same file
    assert search.translations_last([1, 2], lambda i: ("r" if i == 1 else "s", paths[i])) == [1, 2]   # other repository


class NumberedReranker:
    """Row n scores 1 - n/100, so the order before the penalties is the order of the rows."""
    def score(self, question, texts):
        return [1.0 - int(t.rsplit(" ", 1)[1]) / 100 for t in texts]


def test_general_search_ranks_unnamed_adapter_manuals_down(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "CORE_BOOST", 2.0)
    monkeypatch.setattr(search, "ADAPTER_PENALTY", 5.0)
    rows = [("ioBroker/ioBroker.docs", "docs/de/basics/a.md", "doc", "docs"),
            ("ioBroker/ioBroker.docs", "docs/en/basics/a.md", "doc", "docs"),
            ("DrozmotiX/ioBroker.wled", "docs/de/x.md", "doc", "adapter"),
            ("DrozmotiX/ioBroker.wled", "docs/de/y.md", "doc", "adapter"),
            ("ioBroker/ioBroker.javascript", "README.md", "doc", "adapter")]
    index = make_index(tmp_path / "i", rows)
    embedder = type("E", (), {"encode": lambda self, texts: np.ones((1, 5), dtype=np.float32)})()
    paths = lambda searcher, q: [h.path for h in searcher.search(q, 5)]
    core = search.Searcher(index, embedder, NumberedReranker(), core=frozenset({"javascript"}))
    # javascript loses 2 as a core adapter, wled 5; the second wled page goes behind, the English copy to the end
    assert paths(core, "Wie richte ich Backups ein?") == ["docs/de/basics/a.md", "README.md", "docs/de/x.md",
                                                          "docs/de/y.md", "docs/en/basics/a.md"]
    plain = search.Searcher(index, embedder, NumberedReranker())
    assert paths(plain, "Wie richte ich Backups ein?")[:3] == ["docs/de/basics/a.md", "docs/de/x.md", "README.md"]
    assert paths(core, "WLED: Wie richte ich Backups ein?")[:3] == ["docs/de/basics/a.md", "docs/de/x.md", "docs/de/y.md"]


def test_duplicate_text_keeps_the_first_copy_but_takes_the_dev_topic(tmp_path, monkeypatch):
    def fake_collect(config, repos_dir, to_sync, only):
        mk = lambda repo, path, topic: sources.SourceFile(repo, path, Path(path), "c", "MIT", "en", "doc", topic)
        yield mk("ioBroker/ioBroker.docs", "docs/en/adapterref/iobroker.admin/jsonConfig.md", "docs"), "H", "same text"
        yield mk("ioBroker/ioBroker.admin", "packages/jsonConfig/README.md", "dev"), "H", "same text"
        yield mk("ioBroker/ioBroker.docs", "docs/en/basics/a.md", "docs"), "H", "other text"
        yield mk("x/ioBroker.y", "README.md", "adapter"), "H", "other text"
    monkeypatch.setattr(build, "collect", fake_collect)
    staging = tmp_path / "staging"
    staging.mkdir()
    assert build.write_chunks({}, tmp_path, staging, set(), None, None) == 2
    rows = sqlite3.connect(staging / "chunks.db").execute("SELECT repo, topic FROM chunks ORDER BY id").fetchall()
    assert rows == [("ioBroker/ioBroker.docs", "dev"), ("ioBroker/ioBroker.docs", "docs")]


def test_rank_down_keeps_a_developer_source_out_of_general_answers(monkeypatch):
    monkeypatch.setattr(search, "CORE_BOOST", 2.0)
    monkeypatch.setattr(search, "ADAPTER_PENALTY", 5.0)
    jsc = frozenset({"ioBroker/ioBroker.js-controller"})
    path = "packages/controller/doc/classes/AdapterClass.md"
    assert search.core_penalty("createState oder setObject?", "doc", path, "ioBroker/ioBroker.js-controller", "dev", jsc) == 5.0
    assert search.core_penalty("Was ist neu im js-controller 7?", "doc", path, "ioBroker/ioBroker.js-controller", "dev", jsc) == 0.0
    assert search.core_penalty("createState oder setObject?", "doc", path, "ioBroker/ioBroker.js-controller", "dev") == 0.0


def test_sources_json_ranks_down_js_controller_and_treats_whats_new_as_adapter_news():
    config = sources.load_config(ROOT / "sources.json")
    by_repo = {r["repo"]: r for r in config["repos"]}
    assert [r["repo"] for r in config["repos"] if r.get("rank_down")] == ["ioBroker/ioBroker.js-controller"]
    assert sources.topic_of(by_repo["ioBroker/ioBroker.docs"], "docs/en/history/history.md") == "adapter"
    assert "templates/_github/ISSUE_TEMPLATE/*" in by_repo["ioBroker/create-adapter"]["exclude"]


def test_adapter_field_follows_the_topic():
    from iobroker_rag import app
    hit = lambda repo, path, topic: search.Hit(repo, path, "", "", "doc", "en", "MIT", "c", 0.0, 0.0, topic)
    assert app.adapter_of(hit("ioBroker/ioBroker.example", "README.md", "dev")) == "ioBroker.example"
    assert app.adapter_of(hit("ioBroker/ioBroker.docs", "docs/en/basics/a.md", "docs")) == "ioBroker.docs"
    assert app.adapter_of(hit("ioBroker/ioBroker.docs", "docs/en/adapterref/iobroker.hue/README.md", "docs")) == "iobroker.hue"
    assert app.adapter_of(hit("x/ioBroker.shelly", "README.md", "adapter")) == "iobroker.shelly"
