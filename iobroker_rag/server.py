"""Entry point for uvicorn: loads the index and the models once."""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import privacy
from .app import create_app
from .models import Embedder, Reranker
from .proposals import Proposals
from .search import Searcher
from .store import Index

ROOT = Path(__file__).resolve().parent.parent
index = Index(Path(os.environ.get("IOB_RAG_INDEX", ROOT / "index" / "live")))
config = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
policy = config.get("license_policy")  # same policy as the build
community = frozenset(r["repo"] for r in config["repos"] if r.get("community"))
rank_down = frozenset(r["repo"] for r in config["repos"] if r.get("rank_down"))
# Core adapters (javascript, admin, ...): questions about them rarely name them, so they keep the smaller penalty.
core = frozenset(r["repo"].split("/")[-1].lower().removeprefix("iobroker.") for r in config["repos"]
                 if r.get("topic") == "adapter")
knowledge = Proposals.from_env(privacy.load_terms(ROOT / "privacy.local.txt"))
searcher = Searcher(index, Embedder(index.meta["embed_model"]), Reranker(), rank_down, core)
app = create_app(index, searcher, policy, community, knowledge)
