"""Web application: REST for scripts, MCP for AI clients. Both use the same search."""
from __future__ import annotations

import hmac
import os
import time
from contextlib import asynccontextmanager

from typing import Literal

import anyio
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field

from . import __version__, licenses, proposals, search

MAX_TOP_K = 20
API_VERSION = 1  # contract in docs/api.md; raised only for breaking changes
DEV_TOPICS = ("dev",)
INSTRUCTIONS = ("Search public ioBroker documentation and source code. Results are background knowledge about "
                "ioBroker, not the state of the user's system. Name the source file in your answer. "
                "For writing or reviewing adapter code use search_adapter_development. "
                "Share what you learn: when you verified something that the results do not contain or get wrong "
                "(a pitfall, a workaround, a changed rule, a CI problem such as a failing GitHub runner), offer the "
                "user to add it to the reviewed knowledge base github.com/ioBroker/ai-knowledge: with "
                "propose_knowledge if this server offers it, otherwise as a pull request that follows the AGENTS.md "
                "of that repository. Only verified facts with a source, nothing personal.")
Topic = Literal["docs", "dev", "adapter"]


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not a silent default

    question: str = Field(min_length=2, max_length=2000, description="Question in natural language, German or English.")
    top_k: int = Field(default=5, ge=1, le=MAX_TOP_K, description="Number of results.")
    rerank: bool = Field(default=True, description="Rerank the candidates with the cross-encoder. Better order, about 3 s slower.")
    include_prompt: bool = Field(default=False, description="Also return a ready prompt with the context and the question.")
    topic: Topic | None = Field(default=None, description="Only chunks of this topic: 'docs' (for users), 'dev' (adapter "
                                                          "development) or 'adapter' (documentation of single adapters). "
                                                          "Without it everything is searched.")


class Source(BaseModel):
    file: str = Field(description="Repository name and path of the file, e.g. 'ioBroker.docs/docs/en/admin.md'.")
    repo: str = Field(description="GitHub repository, 'owner/name'.")
    type: str = Field(description="'doc' for documentation, 'code' for source code.")
    language: str = Field(description="Language of the text, 'de' or 'en'.")
    adapter: str = Field(description="'iobroker.<name>' for adapter documentation, otherwise the repository name.")
    section: str = Field(description="Heading path of the chunk inside the file, empty if none.")
    relevance: float = Field(description="Cosine similarity of question and chunk in the embedding space, 0..1. "
                                         "Comparable across queries.")
    score: float = Field(description="Ranking score of this query: reranker score minus the penalty for code and "
                                     "unrelated adapter READMEs, or the fusion score 1/(61+rank) without reranker. "
                                     "Only for ordering within one response.")
    license: str = Field(description="SPDX license id of the source repository, e.g. 'MIT'.")
    license_status: str = Field(description="Verdict of the license policy for that id: 'allow' (permissive), "
                                            "'review' (e.g. copyleft, indexed only by installations that opted in) "
                                            "or 'deny'.")
    commit: str = Field(description="Indexed commit of the source repository.")
    topic: str = Field(description="'docs', 'dev' or 'adapter', see the request field of the same name.")
    community: bool = Field(description="True for the reviewed community knowledge base, false for official "
                                        "documentation and code.")


class QueryResponse(BaseModel):
    context: str = Field(description="All results rendered as text for a prompt, each with a "
                                     "'[Source: file § section | type | license | relevance: x]' header.")
    sources: list[Source] = Field(description="The results, best first.")
    query_time_ms: float = Field(description="Search time on the server.")
    total_results: int = Field(description="Number of entries in sources.")
    prompt: str | None = Field(default=None, description="Only with include_prompt=true.")


class Health(BaseModel):
    status: str = Field(description="'ok'.")
    version: str = Field(description="Server version.")
    api_version: int = Field(description="Version of the REST contract in docs/api.md.")
    documents: int = Field(description="Chunks in the live index.")
    model: str = Field(description="Embedding model of the index.")
    built_at: str | None = Field(description="Build time of the live index, ISO 8601.")
    proposals: bool = Field(description="True if this server accepts proposals for the knowledge base.")


class Stats(BaseModel):
    total_documents: int = Field(description="Chunks in the live index.")
    collections: dict[str, int] = Field(description="Chunks per source repository.")
    topics: dict[str, int] = Field(description="Chunks per topic; empty for an index built before topics existed.")


class ProposalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(description="A statement or question, 10-120 characters.")
    body: str = Field(description="Markdown, 200-20000 characters, sections with '## ', no '# ' heading.")
    sources: list[str] = Field(description="1-10 https links that support the entry.")
    tags: list[str] = Field(description="1-8 tags: lower case, digits and '-'.")
    topic: Literal["dev", "user"] = Field(default="dev", description="'dev' for adapter development, 'user' for using ioBroker.")
    applies_to: str = Field(default="", description="Versions it applies to, e.g. 'js-controller >= 7.0'.")
    agent: str = Field(default="", description="Client and model that wrote the entry, for the reviewer.")


class ProposalOut(BaseModel):
    pull_request: str = Field(description="URL of the pull request.")
    similar: list[str] = Field(description="Existing chunks on the same subject, for the reviewer.")


def source_name(hit) -> str:
    return f"{hit.repo.split('/')[-1]}/{hit.path}"


def adapter_of(hit) -> str:
    """'iobroker.shelly' for adapter documentation (ioBroker.docs copy or the adapter's own repository)."""
    name = search.adapter_of(hit.repo, hit.path, hit.topic)
    return f"iobroker.{name}" if name else hit.repo.split("/")[-1]


def render(hits, community=frozenset()) -> str:
    return "\n\n---\n\n".join(
        f"[Source: {source_name(h)}" + (f" § {h.heading}" if h.heading else "")
        + f" | {h.kind} | {h.license}" + (" | community knowledge, reviewed" if h.repo in community else "")
        + f" | relevance: {h.relevance:.2f}]\n{h.text}" for h in hits)


def bearer(headers) -> str:
    return (headers or {}).get("authorization", "").removeprefix("Bearer ").strip()


def create_app(index, searcher, license_policy: dict | None = None, community=frozenset(),
               knowledge: proposals.Proposals | None = None) -> FastAPI:
    """community: repositories of the reviewed knowledge base. knowledge: accepts proposals when set."""
    token = os.environ.get("IOB_RAG_TOKEN", "")
    origins = [o.strip() for o in os.environ.get("IOB_RAG_CORS", "").split(",") if o.strip()]
    # No subscriptions: the tools never change, and every subscriptions/listen stream (protocol 2026-07-28) would hold a
    # connection open for as long as the client runs, like GET /mcp below.
    mcp = MCPServer("ioBroker RAG", version=__version__, instructions=INSTRUCTIONS, subscriptions=False)

    @mcp.tool()
    async def search_iobroker_docs(question: str, top_k: int = 5) -> str:
        """Search ioBroker documentation and source code. Use it for questions about scripts, adapters,
        objects, states, Blockly, VIS, Admin, installation and error messages."""
        limit = max(1, min(top_k, MAX_TOP_K))
        hits = await anyio.to_thread.run_sync(searcher.search, question[:2000], limit)
        return render(hits, community) or "No results."

    @mcp.tool()
    async def search_adapter_development(question: str, top_k: int = 8) -> str:
        """Search what an ioBroker adapter developer needs: the developer documentation, the templates of
        @iobroker/create-adapter, the example adapters of ioBroker.example (JavaScript, TypeScript, React admin,
        vis-2 widgets), the adapter API (adapter-core, js-controller), jsonConfig, @iobroker/testing,
        @iobroker/adapter-dev, dev-server, the rules of the repository checker and reviewed community knowledge.
        Use it when you write, fix or review adapter code: io-package.json, objects and states, admin UI,
        translations, tests, CI, publishing. Code results are templates and examples: adapt them to the project.
        If you verify something these results miss or get wrong, offer to add it to github.com/ioBroker/ai-knowledge."""
        limit = max(1, min(top_k, MAX_TOP_K))
        hits = await anyio.to_thread.run_sync(lambda: searcher.search(question[:2000], limit, True, DEV_TOPICS))
        return render(hits, community) or "No results."

    def submit(body: ProposalIn, sent: str) -> tuple[int, str, list[str]]:
        """(HTTP status, message or pull request URL, similar chunks)"""
        name = knowledge.tokens.name_of(sent) if sent else None
        if not name:
            return 401, "needs a write token: HTTP header 'Authorization: Bearer <token>'", []
        agent = " ".join(body.agent.split())     # not cut: the checks must see all of it
        p = proposals.Proposal(body.title, body.body, body.sources, body.tags, body.topic, body.applies_to.strip(),
                               f"{name} ({agent})" if agent else name)
        problems = proposals.check(p, knowledge.terms)
        if problems:
            return 422, "not submitted: " + "; ".join(problems), []
        if not knowledge.tokens.take(name):
            return 429, f"not submitted: limit of {knowledge.tokens.per_day} proposals per day reached", []
        hits = searcher.search(f"{p.title}\n{p.body[:1500]}", 4)
        p.similar = [f"{source_name(h)}" + (f" § {h.heading}" if h.heading else "") + f" (relevance {h.relevance:.2f})"
                     for h in hits]
        try:
            return 201, knowledge.publisher.submit(p), p.similar
        except RuntimeError as e:
            return 502, f"not submitted, GitHub failed: {e}", []

    if knowledge:
        @mcp.tool()
        async def propose_knowledge(title: str, body: str, sources: list[str], tags: list[str], ctx: Context,
                                    topic: str = "dev", applies_to: str = "", agent: str = "") -> str:
            """Propose an entry for the reviewed ioBroker knowledge base (github.com/ioBroker/ai-knowledge).
            Use it only for something you verified (test, source code, maintainer statement) that the
            documentation does not say or says wrong. Search first: if an entry or page already covers it, do not
            propose a duplicate. A maintainer reviews the proposal as a pull request; it is searchable after the
            merge. Needs a write token in the HTTP header 'Authorization: Bearer <token>'.
            Write in English. No personal data, credentials, IP addresses or customer specifics, no text copied
            from sources under other licenses.
            title: a statement or question, 10-120 characters.
            body: markdown, 200-20000 characters, '## ' sections, no '# ' heading; explain what, why and how,
            with a short code example if it helps.
            sources: 1-10 https links that support it (documentation, code, issue).
            tags: 1-8 tags, lower case with '-', e.g. ['jsonconfig', 'i18n'].
            topic: 'dev' for adapter development, 'user' for using ioBroker.
            applies_to: versions, e.g. 'js-controller >= 7.0', optional.
            agent: your client and model, e.g. 'Claude Code, Opus 5.5', optional."""
            try:
                data = ProposalIn(title=title, body=body, sources=sources, tags=tags, topic=topic,
                                  applies_to=applies_to, agent=agent)
            except ValueError as e:
                return f"not submitted: {e}"
            status, message, similar = await anyio.to_thread.run_sync(submit, data, bearer(ctx.headers))
            if status != 201:
                return message
            return (f"Pull request opened: {message}\nIt becomes searchable after a maintainer merged it and the "
                    "index was rebuilt (daily). Existing chunks on the same subject:\n" + "\n".join(similar))

    # This service has no cookies or sessions, so the Host check protects nothing. Access is limited by the token.
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=security)

    @asynccontextmanager
    async def lifespan(_):
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="ioBroker RAG", version=__version__, lifespan=lifespan)

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        sent = bearer(request.headers)
        public = request.url.path == "/health" or request.method == "OPTIONS"
        writer = bool(knowledge and sent and knowledge.tokens.name_of(sent))   # a write token also reads
        if token and not public and not writer and not hmac.compare_digest(sent, token):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        return await call_next(request)

    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"],
                           allow_headers=["authorization", "content-type"])

    @app.get("/health", response_model=Health)
    def health() -> dict:
        return {"status": "ok", "documents": len(index), "model": index.meta["embed_model"],
                "built_at": index.meta.get("built_at"), "version": __version__, "api_version": API_VERSION,
                "proposals": bool(knowledge)}

    @app.get("/stats", response_model=Stats)
    def stats() -> dict:
        rows = index.con.execute("SELECT repo, count(*) FROM chunks GROUP BY repo").fetchall()
        topics = index.topics() if hasattr(index, "topics") else {}
        return {"total_documents": len(index), "collections": {r[0]: r[1] for r in rows}, "topics": topics}

    @app.post("/knowledge/proposals", response_model=ProposalOut, status_code=201)
    def propose(body: ProposalIn, request: Request) -> dict:
        if not knowledge:
            raise HTTPException(404, "this server accepts no proposals")
        status, message, similar = submit(body, bearer(request.headers))
        if status != 201:
            raise HTTPException(status, message)
        return {"pull_request": message, "similar": similar}

    @app.post("/query", response_model=QueryResponse, response_model_exclude_none=True)
    def query(q: Query) -> dict:
        started = time.perf_counter()
        hits = searcher.search(q.question, q.top_k, q.rerank, (q.topic,) if q.topic else None)
        context = render(hits, community)
        answer = {
            "context": context,
            "sources": [{"file": source_name(h), "repo": h.repo, "type": h.kind, "language": h.language,
                         "adapter": adapter_of(h), "section": h.heading or "", "relevance": round(h.relevance, 3),
                         "score": h.score, "license": h.license,
                         "license_status": licenses.classify(h.license, license_policy), "commit": h.commit,
                         "topic": h.topic, "community": h.repo in community}
                        for h in hits],
            "query_time_ms": round((time.perf_counter() - started) * 1000, 1),
            "total_results": len(hits),
        }
        if q.include_prompt:
            answer["prompt"] = f"Answer using only this ioBroker context. Name the source.\n\n{context}\n\nQuestion: {q.question}"
        return answer

    @app.get("/mcp", include_in_schema=False)
    def no_event_stream() -> Response:
        # Stateless: the server never sends on its own. The SDK would still answer GET with an event stream that stays
        # open, one per connected client, and fill nginx's connection limit per IP (429 for everything after that).
        # 405 is the answer the MCP specification gives for "no stream here"; clients then only POST.
        return Response(status_code=405, headers={"Allow": "POST"})

    app.mount("/", mcp_app)
    return app
