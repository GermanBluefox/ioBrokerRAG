# Changelog

## Unreleased
- Topics: every chunk is `docs` (for users), `dev` (adapter development) or `adapter` (documentation of one adapter). `sources.json` sets them per entry (`topic`) or per path (`topic_paths`). `/query` takes an optional `topic`, the results report `topic` and `community`, `/stats` counts chunks per topic. An index built before topics keeps working; the next rebuild adds them, no `--full` needed.
- New MCP tool `search_adapter_development`: searches only the topic `dev`, without ranking code down.
- The MCP server instructions ask agents to share what they verified and the results miss (a pitfall, a workaround, a changed rule, a CI problem): with `propose_knowledge` where the server offers it, otherwise as a pull request to `ioBroker/ai-knowledge`.
- New developer sources: the templates of `create-adapter` (`templates/`, `src/lib/core/questions.ts`), all examples of `ioBroker.example`, `@iobroker/testing`, `@iobroker/adapter-dev`, `dev-server` and the rules of `ioBroker.repochecker`. The developer pages of ioBroker.docs, jsonConfig, adapter-core, js-controller and the socket libraries are marked `dev`.
- Per source: `suffixes` (file types, e.g. `.yml`, `.jsx`, `.mjs` for the examples) and `exclude` (path patterns, e.g. `*/i18n/*`).
- Fix: repositories named like adapters (`ioBroker.docs`, `ioBroker.repositories`, `ioBroker.socket-classes`) were ranked down like unrelated adapter READMEs on every general question since 0.4.0, the whole core documentation included. Only generated adapter sources and sources with `"topic": "adapter"` (javascript, admin, simple-api, mcp, the "What's new" pages of ioBroker.docs) are treated as adapters now. `"rank_down": true` keeps js-controller out of general answers unless the question names it; the developer search is not affected. Measured on the live results of 2026-12-16 (re-ranking of the returned top 20): release set hits@1 19 → 22, hits@5 25 → 27, MRR 0.714 → 0.784; practice set hits@1 26 → 28, hits@5 43 → 43, MRR 0.481 → 0.505. Takes effect with the next rebuild.
- Fix: the rebuild stopped since the check for missing include paths (#14): `ioBroker.simple-api` has no `docs/` and `ioBroker.admin` removed `src-admin/README.md` in October. Both are out of `sources.json`, and `tools/check_sources.py` now reports include paths that do not exist on the branch. A staging index whose chunks were never written (a build that failed there) is built again instead of resumed; before, the rebuild "embedded" nothing and its test stopped with `cannot mmap an empty file`.
- Fix: `GET /mcp` answers 405. The stateless MCP server sends nothing on its own, but the SDK opened an event stream for every connected client and kept it open. nginx counts each as a connection of that IP, and with 4 clients on one address (several agent sessions, or users behind one NAT) every further request got 429. Clients with protocol 2026-07-28 hold the same kind of stream with `subscriptions/listen`: the server offers no subscriptions now (`listChanged: false`), its tools never change.
- Ranking: adapter manuals no longer crowd out the core documentation in general answers. The documentation of an adapter the question does not name loses `IOB_RAG_ADAPTER_PENALTY` (5) instead of 2; core adapters (javascript, admin, simple-api, mcp) keep 2. Only the first chunk of such an adapter stays in front. The same page in another language goes behind the other results, also in the developer search. Measured on the live top 20 of 2026-12-17: release set hits@1 21 → 22, MRR 0.765 → 0.797; practice set hits@1 28 → 32, hits@5 43 → 52, MRR 0.504 → 0.593; developer set MRR 0.390 → 0.412. Details in `docs/operations.md`.
- New source: `docs/systemHealth.md` of ioBroker.admin, the description of the system health (checks, findings, repairs, the findings of adapters), e.g. that a command still without `ack` after 10 minutes is reported as not confirmed. Topic `adapter`, like the rest of admin.
- Community knowledge base: [ioBroker/ai-knowledge](https://github.com/ioBroker/ai-knowledge) is a source with `community: true`; its results are marked `community knowledge, reviewed`.
- Proposals: with `IOB_RAG_WRITE_TOKENS` and `IOB_RAG_GITHUB_TOKEN` the server offers the MCP tool `propose_knowledge` and `POST /knowledge/proposals`. A proposal is checked (length, sources, tags, credentials, private addresses, privacy list) and becomes a pull request in the knowledge base; nothing reaches the index before a maintainer merged it.
- The server unit reads `/etc/default/iobroker-rag` like the rebuild; before, `IOB_RAG_TOKEN` and the tokens for proposals never reached the server. The rebuild drops these tokens for its test server. `docs/operations.md` describes the update of an installation; the units have to be copied again.
- The rebuild timer runs daily instead of weekly, so merged knowledge is searchable the next day. Incremental builds embed only changed chunks.
- REST API version 1, documented in `docs/api.md`: request and response fields, errors, stability rules. `/openapi.json` now describes the response of `/query`, `/health` and `/stats`.
- `/query` sources have two new fields: `repo` and `license_status` (`allow` / `review` / `deny`, from the license policy in `sources.json`).
- `/health` reports `api_version`.
- Unknown request fields are rejected with 422 instead of being ignored.

## 0.4.0
- Adapter documentation from the ioBroker Latest repository: `tools/sync_adapters.py` generates `sources.adapters.json` (README, `docs/`, CHANGELOG of every adapter with an allowed license). English `adapterref` copies in ioBroker.docs are skipped for indexed adapters, translations stay.
- License policy in `sources.json` (`allow` / `review` / `deny`), applied by the generator and by `tools/check_sources.py`; documented in `CONTRIBUTING.md`. This installation indexes `review` sources too (`index_review: true`), copyleft documentation is read locally only.
- Incremental rebuild: repositories whose remote tip equals the indexed commit are not fetched, chunks with unchanged text take their vector from the live index. `--full` or `FULL=1` for a complete rebuild.
- `/query` names the adapter for results from adapter repositories; general questions are not drowned by adapter READMEs (same penalty as for `adapterref`).

## 0.3.0
- Requires Python 3.12 or 3.13 (numpy 2.5 dropped 3.11).
- The `@iobroker/ai-gui` tool accepts an optional token for a service with `IOB_RAG_TOKEN`.
- The rebuild script reads `IOB_RAG_OLLAMA` from `/etc/default/iobroker-rag` instead of a built-in address.

## 0.2.0
- MCP endpoint, optional token, CORS, tool for `@iobroker/ai-gui`.
- Tested weekly rebuild with automatic switch.

## 0.1.0
- Hybrid search with BGE-M3, BM25 and reranker over an allowlist of public repositories.
