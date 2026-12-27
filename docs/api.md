# REST API

API version 1. The machine-readable schema is served at `/openapi.json`, an interactive page at `/docs`.

## Stability

The fields and value meanings below are the contract for API version 1. `GET /health` reports `api_version`.

- **Compatible changes** keep the API version: new optional request fields, new response fields, new endpoints. Clients must ignore response fields they do not know.
- **Breaking changes** raise `api_version` and are announced in the [changelog](../CHANGELOG.md). Examples: removing or renaming a field, changing its type or meaning, a stricter request limit.
- **Request fields must be known.** An unknown request field is rejected with 422, so a misspelt field is not silently replaced by a default.

## Authentication

If the server sets `IOB_RAG_TOKEN`, every request except `GET /health` needs `Authorization: Bearer <token>`. Without a token or with a wrong token the server answers 401. Browser access needs `IOB_RAG_CORS`, see [integrations](integrations.md).

## `POST /query`

Searches the index and returns the best chunks.

Request:

```json
{"question": "Wie setze ich einen State mit ack=true?", "top_k": 3, "rerank": true, "include_prompt": false}
```

```json
{"question": "Which fields does io-package.json need for a new adapter?", "topic": "dev"}
```

| Field | Type | Default | Meaning |
|---|---|---|---|
| `question` | string, 2–2000 characters | required | Question in natural language, German or English |
| `top_k` | integer, 1–20 | 5 | Number of results |
| `rerank` | boolean | true | Rerank the candidates with the cross-encoder. Better order, about 3 s instead of about 0.3 s on a CPU. |
| `include_prompt` | boolean | false | Also return a ready prompt with the context and the question |
| `topic` | string | none | Only chunks of this topic: `docs` (documentation for users), `dev` (adapter development: developer docs, adapter API, `create-adapter` templates, `ioBroker.example`, testing, repository checker, community knowledge for developers) or `adapter` (documentation of single adapters). Without it everything is searched. With a topic, code and adapter READMEs are not ranked down. An index built before topics existed ignores the filter. |

Response:

```json
{
  "context": "[Source: ioBroker.docs/docs/en/adapterref/iobroker.javascript/javascript.md § ... > setState | doc | MIT | relevance: 0.74]\n### setState\n...",
  "sources": [
    {
      "file": "ioBroker.docs/docs/en/adapterref/iobroker.javascript/javascript.md",
      "repo": "ioBroker/ioBroker.docs",
      "type": "doc",
      "language": "en",
      "adapter": "iobroker.javascript",
      "section": "The following functions can be used in scripts: > setState",
      "relevance": 0.739,
      "score": 9.58,
      "license": "MIT",
      "license_status": "allow",
      "commit": "8cfdf355c84fb6145b5bd507c40f5ab57fa8b14b",
      "topic": "adapter",
      "community": false
    }
  ],
  "query_time_ms": 3051.2,
  "total_results": 1
}
```

| Field | Type | Meaning |
|---|---|---|
| `context` | string | All results rendered as text for a prompt. Each result starts with a `[Source: file § section \| type \| license \| relevance: x]` header, results are separated by `---`. |
| `sources` | list | The results, best first. Fields below. |
| `query_time_ms` | number | Search time on the server |
| `total_results` | integer | Number of entries in `sources` |
| `prompt` | string | Only present with `include_prompt: true` |

Fields of each entry in `sources`:

| Field | Type | Meaning |
|---|---|---|
| `file` | string | Repository name and path, e.g. `ioBroker.docs/docs/en/admin.md` |
| `repo` | string | GitHub repository, `owner/name` |
| `type` | string | `doc` for documentation, `code` for source code |
| `language` | string | `de` or `en` |
| `adapter` | string | `iobroker.<name>` for adapter documentation (copy in ioBroker.docs or the adapter's own repository), otherwise the repository name |
| `section` | string | Heading path of the chunk inside the file, empty if none |
| `relevance` | number, 0–1 | Cosine similarity of question and chunk in the embedding space. Comparable across queries. |
| `score` | number | Ranking score of this query. With reranker: reranker score minus the penalty for code and unrelated adapter READMEs. Without reranker: fusion score `1/(61+rank)`. Only for ordering within one response. |
| `license` | string | SPDX id of the source repository's license, e.g. `MIT`, `Apache-2.0` |
| `license_status` | string | Verdict of the license policy in `sources.json` for that id: `allow` (permissive), `review` (e.g. GPL, AGPL; indexed only by installations with `index_review: true`) or `deny` |
| `commit` | string | Indexed commit of the source repository |
| `topic` | string | `docs`, `dev` or `adapter`, see the request field |
| `community` | boolean | `true` for the reviewed community knowledge base ([ioBroker/ai-knowledge](https://github.com/ioBroker/ai-knowledge)), `false` for official documentation and code. In `context` such results carry `community knowledge, reviewed` in their header. |

A client that may only pass on permissively licensed text keeps the entries with `license_status == "allow"`.

Errors: 422 with a `detail` list for an invalid request (missing or too short question, `top_k` out of range, wrong type, unknown field, invalid JSON); 401 for a missing or wrong token.

## `GET /health`

```json
{"status": "ok", "version": "0.5.0", "api_version": 1, "documents": 67660, "model": "BAAI/bge-m3", "built_at": "2026-11-05T19:09:48+0100", "proposals": true}
```

`documents` is the number of chunks in the live index, `built_at` the build time of that index, `proposals` whether the server accepts proposals for the knowledge base. Needs no token.

## `GET /stats`

```json
{"total_documents": 67660, "collections": {"ioBroker/ioBroker.docs": 30883, "ioBroker/ioBroker.js-controller": 6368}, "topics": {"docs": 31000, "dev": 9000, "adapter": 27660}}
```

Chunks per source repository and per topic (`topics` is empty for an index built before topics existed).

## `POST /knowledge/proposals`

Proposes an entry for the reviewed knowledge base. The server opens a pull request in [ioBroker/ai-knowledge](https://github.com/ioBroker/ai-knowledge); the entry is searchable only after a maintainer merged it and the index was rebuilt. Only on servers that set `IOB_RAG_WRITE_TOKENS` and `IOB_RAG_GITHUB_TOKEN` (see [operations](operations.md)); otherwise 404. Needs `Authorization: Bearer <write token>`.

```json
{"title": "jsonConfig labels are translation keys", "body": "...markdown...", "tags": ["jsonconfig", "i18n"],
 "sources": ["https://github.com/ioBroker/ioBroker.admin/blob/master/packages/jsonConfig/README.md"],
 "topic": "dev", "applies_to": "admin >= 7.0", "agent": "Claude Code, Opus 5.5"}
```

| Field | Type | Default | Meaning |
|---|---|---|---|
| `title` | string, 10–120 characters | required | A statement or question; becomes the heading and the file name |
| `body` | string, 200–20000 characters | required | Markdown with `## ` sections, no `# ` heading, no front matter |
| `sources` | list of 1–10 https URLs | required | Documentation, code or issues that support the entry |
| `tags` | list of 1–8 strings | required | Lower case letters, digits and `-` |
| `topic` | `dev` or `user` | `dev` | Adapter development or using ioBroker |
| `applies_to` | string, up to 80 characters | empty | Versions, e.g. `js-controller >= 7.0` |
| `agent` | string | empty | Client and model, shown to the reviewer; at most 100 characters together with the name of the write token |

Response 201: `{"pull_request": "https://github.com/ioBroker/ai-knowledge/pull/12", "similar": ["ioBroker.docs/docs/en/dev/adapterjsonconfig.md § ... (relevance 0.81)"]}`. `similar` lists existing chunks on the same subject; they are also in the pull request for the reviewer.

Errors: 401 without a valid write token; 422 when a check fails (length, tags, sources, something that looks like a credential, a private IP or e-mail address, a term of the server's privacy list), with the reasons in `detail`; 429 when the token used its daily limit; 502 when GitHub failed.

## MCP

Streamable HTTP at `/mcp` with the tools `search_iobroker_docs(question, top_k)`, `search_adapter_development(question, top_k)` and, on servers that accept proposals, `propose_knowledge(...)`. They return the rendered `context` or a message, see [integrations](integrations.md). The MCP tools are not part of this REST contract.
