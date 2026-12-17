# Integrations

The service speaks two protocols on the same port.

## REST
`POST /query` with `{"question": "...", "top_k": 5}` returns `context` and `sources` with file, license and license status per result. Request and response fields, errors and the stability rules: [REST API](api.md). `GET /health` needs no token.

## MCP
Streamable HTTP at `/mcp` with these tools:

| Tool | For |
|---|---|
| `search_iobroker_docs(question, top_k=5)` | Everything: user documentation, adapters, scripts, error messages |
| `search_adapter_development(question, top_k=8)` | Writing or reviewing adapter code. Searches only the topic `dev`: developer documentation, adapter API (adapter-core, js-controller), jsonConfig, `create-adapter` templates, the example adapters of `ioBroker.example`, `@iobroker/testing`, `@iobroker/adapter-dev`, dev-server, the repository checker rules and the community knowledge for developers. Code is not ranked down here. |
| `propose_knowledge(title, body, sources, tags, topic, applies_to, agent)` | Only on servers that accept proposals and only with a write token: opens a pull request in [ioBroker/ai-knowledge](https://github.com/ioBroker/ai-knowledge). See [REST API](api.md#post-knowledgeproposals) for the fields and checks. |

Example for a client configuration:

```json
{"mcpServers": {"iobroker-docs": {"type": "http", "url": "http://<host>:8321/mcp"}}}
```

Claude Code, read only and with a write token for proposals:

```bash
claude mcp add --transport http iobroker-docs https://rag.iobroker.net/mcp
claude mcp add --transport http iobroker-docs https://rag.iobroker.net/mcp --header "Authorization: Bearer <write token>"
```

An agent that develops adapters works best with an instruction like this in its `AGENTS.md` or `CLAUDE.md`:

> Before you write ioBroker adapter code, search with `search_adapter_development`; ioBroker changes faster than your training data. When you verified something the documentation does not say, propose it with `propose_knowledge`.

## ioBroker editors (`@iobroker/ai-gui`)
`integrations/ai-gui/searchIoBrokerDocs.ts` is a tool for `createToolSet` of `@iobroker/ai-gui` 0.0.5.

```ts
createToolSet(ioBrokerReadTools(socket), searchIoBrokerDocsTool('http://<host>:8321', '<token>'));
```

It runs in the browser: set `IOB_RAG_CORS` to the origin of the editor. A page served over HTTPS cannot call an HTTP service, so that setup needs a reverse proxy with TLS. The second argument is optional and is sent as `Authorization: Bearer` for a service with `IOB_RAG_TOKEN`. Every user of the editor can read that token, so it keeps other clients on the network away, not the editor's users.

Tested so far (2026-11-03): the file compiles against the published types, `createToolSet(...).run('search_iobroker_docs', ...)` returns the rendered context with and without token, and a page in WebKit reaches the service when its origin is in `IOB_RAG_CORS` and is blocked by the preflight when it is not. Not yet tested inside a real editor build of `admin`, `javascript` or `vis-2`.

## Configuration
| Variable | Purpose |
|---|---|
| `IOB_RAG_TOKEN` | if set, every request except `/health` needs `Authorization: Bearer <token>` |
| `IOB_RAG_CORS` | comma separated origins allowed from a browser |
| `IOB_RAG_RERANK_POOL` | candidates for the reranker, fewer is faster |
| `IOB_RAG_CORE_BOOST` | penalty for code and for core adapters (javascript, admin, simple-api, mcp) the question does not name, default 2, 0 turns it off |
| `IOB_RAG_ADAPTER_PENALTY` | penalty for the documentation of any other adapter and for `rank_down` sources the question does not name, default 5 |
| `IOB_RAG_INDEX` | index directory |
| `IOB_RAG_OLLAMA` | build embeddings through Ollama, e.g. on a GPU machine |
| `IOB_RAG_WRITE_TOKENS` | `name:token` pairs, comma separated, for `propose_knowledge`; a write token also reads |
| `IOB_RAG_GITHUB_TOKEN` | token of the bot account that opens the pull requests |
| `IOB_RAG_KNOWLEDGE_REPO` | repository of the knowledge base, default `ioBroker/ai-knowledge` |
| `IOB_RAG_KNOWLEDGE_FORK` | the bot's fork of it; without it the bot needs write access to the repository |
| `IOB_RAG_PROPOSALS_PER_DAY` | proposals per write token and day, default 20 |
