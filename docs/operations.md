# Operations

Requirements: about 6 GB RAM and 16 GB disk with reranker. The embedding step takes about one second per chunk without GPU, or about 20 minutes in total on a GPU through Ollama.

1. Copy the repository to `/opt/iobroker-rag`, create the venv, download the models once into `hf/`.
2. Install the units and start them, see [Update](#update) for the commands.
3. Optional: put settings into `/etc/default/iobroker-rag`, e.g. `IOB_RAG_OLLAMA=http://<gpu-host>:11434` so the daily rebuild embeds on a GPU. The server and the rebuild both read this file.

`/etc/default/iobroker-rag` may hold tokens, so create it readable for the service only (the default of Debian is 644):

    touch /etc/default/iobroker-rag
    chown root:rag /etc/default/iobroker-rag
    chmod 640 /etc/default/iobroker-rag

`rebuild.sh` reads it as a shell script: one `NAME=value` per line, no spaces in a value. Restart `iobroker-rag` after a change.

## Update

The units are copies in `/etc/systemd/system`, so a `git pull` alone does not change them. As root, with the checkout owned by `rag`:

    cd /opt/iobroker-rag
    runuser -u rag -- git pull --ff-only
    runuser -u rag -- .venv/bin/pip install -r requirements.txt
    cp deploy/iobroker-rag.service deploy/iobroker-rag-rebuild.service deploy/iobroker-rag-rebuild.timer /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable iobroker-rag
    systemctl enable --now iobroker-rag-rebuild.timer
    systemctl restart iobroker-rag
    curl -s localhost:8321/health
    systemctl start --no-block iobroker-rag-rebuild    # first rebuild, brings new sources and topics
    journalctl -fu iobroker-rag-rebuild

The rebuild restarts the server when it is done. On a new installation without an index, run the rebuild before the server. With `Persistent=true` the timer catches up on a run that was missed while the machine was off.

The rebuild writes to `index/staging`, tests it on a spare port with `eval/run.py` and switches only if the test passes. The previous index stays in `index/previous`. To go back, swap `index/live` and `index/previous` and restart the service.

Put private terms into `privacy.local.txt` (never committed). They block chunks during the build, and `tools/check_release.py` checks tracked files before a push.

## Sources

`sources.json` is the hand-made core list. `sources.adapters.json` is generated from the ioBroker Latest repository:

    GITHUB_TOKEN=$(gh auth token) tools/sync_adapters.py

About 1,700 GitHub API calls, 80 seconds with a token (the anonymous limit of 60 calls per hour is not enough). Run it before a build when the adapter list should follow the Latest repository, and commit the result. `tools/check_sources.py` verifies both files against GitHub and the license policy (see `CONTRIBUTING.md`). Repositories whose license the policy denies are listed under `skipped` with a link; nothing of them is indexed.

State on 2026-12-15: 918 adapters in Latest, 897 listed (871 `allow`, 26 `review`, not indexed by default), 21 skipped (16 denied licenses, 5 already in `sources.json`).

`tools/check_sources.py` compares the lists with GitHub every Monday in CI. A `repository not found` means the author deleted or moved the repository; run `sync_adapters.py` again and commit the result.

## Incremental rebuild

Every build without `--full` is incremental:

1. `git ls-remote` for every repository already in the live index (8 in parallel). Repositories whose tip equals the indexed commit are not fetched; the existing checkout is used. 810 repositories take about 55 seconds.
2. Chunks are always written from scratch, so deleted files and removed repositories do not survive. The log lists `changed`, `new`, `removed` and `unreachable` repositories; an unreachable one keeps its old checkout.
3. Every chunk whose heading and text are unchanged takes its vector from the live index (SHA-1 of the text). Only new or changed chunks are embedded. `meta.embedding` in `chunks.db` records how many were embedded and how many reused.

`--full` (or `FULL=1 deploy/rebuild.sh`) fetches and embeds everything; needed after a change of the embedding model, which otherwise disables the reuse automatically (model name and dimension are compared).

Checkouts are sparse: only the included directories and the root files are downloaded (`--filter=blob:none --sparse`). Every sync runs `sparse-checkout set` again, so a checkout left incomplete by an interrupted build, or one whose `include` list grew, is repaired on the next sync; `plan_sync` lists such repositories as `incomplete` and syncs them even when the remote tip did not move. A hand-made source whose include path is still missing stops the build before embedding (#14). Existing full checkouts become sparse on their next sync.

### Numbers

First full build with all adapters, 2026-11-05, production machine (4 cores, 6 GB RAM, no GPU, embeddings through Ollama on a GPU host):

| | before (core only) | after (core + 819 adapters) |
|---|---|---|
| repositories | 15 | 834 (829 with chunks) |
| chunks | 61,903 | 67,660 (core 39,166, adapters 28,494) |
| of which ioBroker.docs | 53,928 | 30,883 (English `adapterref` copies dropped) |
| checkouts on disk | 2.3 GB | 3.5 GB (sparse) |
| index on disk | 551 MB | 302 MB |
| clone + chunk | | 29 min |
| embedding (GPU via Ollama, `--full`) | about 20 min | 27 min (67,660 vectors, 42/s) |
| build total incl. test and switch | | 59 min |
| RAM peak of the build | | 3.8 GB |

The index got smaller because the English adapter READMEs copied into ioBroker.docs were indexed once per adapter before and are now replaced by the original. The 24 `review` adapters are included on this installation (`index_review: true`).

Retrieval test (`eval/run.py`, top 5 with reranker), before → after:

| set | hits@1 | hits@5 | MRR |
|---|---|---|---|
| release set, 30 questions | 21 → 20 | 27 | 0.768 |
| practice set, 65 questions | 31 → 28 | 54 → 49 | 0.608 → 0.539 |

The adapter sources did not improve the practice set; five questions lost their top-5 hit. All of them are general questions (orphaned objects, disabling an instance, VIS bindings, error messages) whose answer lives in the core documentation and that are now answered with chunks of unrelated adapter READMEs, mostly the German `adapterref` copies and adapter `docs/` folders. Two variants were measured against the same index and rejected: a rerank pool that puts unpenalized chunks first (release 26/30, practice 47/65) and `IOB_RAG_CORE_BOOST=4` (release 27/30 with hits@1 19, practice 48/65 with hits@1 30, MRR 0.552). The reranker, not the candidate pool, prefers the adapter chunks; a quota per source type is the next thing to try.

### Ranking fix in 0.5.0

Since 0.4.0 every repository whose name looks like an adapter (`ioBroker.docs`, `ioBroker.js-controller`, ...) lost `CORE_BOOST` on general questions, so the core documentation competed with 800 adapter READMEs on equal terms. That explains a part of the drop above. 0.5.0 decides by topic: only `adapter` chunks (generated sources, javascript, admin, simple-api, mcp, the "What's new" pages of ioBroker.docs) and `rank_down` sources (js-controller) are ranked down when the question does not name them.

Measured without a new build: the live server's top 20 for both sets (2026-12-16), the old penalty added back to the score and the new one subtracted. The server reranks 24 candidates and returns 20, so a chunk on rank 21 to 24 that the fix would lift is missing; the numbers after are a lower bound.

| set | hits@1 | hits@5 | MRR |
|---|---|---|---|
| release set, 30 questions | 19 → 22 | 25 → 27 | 0.714 → 0.784 |
| practice set, 65 questions | 26 → 28 | 43 → 43 | 0.481 → 0.505 |

Rejected variants on the same data: without the "What's new" pages as `adapter` and without `rank_down` for js-controller (release hits@1 20, MRR 0.744; `history.md`, a 366 KB page of adapter news, became the first result for questions about MCP and Pushover); half the penalty for all `dev` documentation in general answers (release hits@1 21, practice hits@1 29, MRR 0.513).

### Adapter manuals in general answers

0.5.0 still answered many general questions with the manual of one adapter: for "How do I create an alias for a state?" a page of the wled adapter came first, for script questions two of the first four results were wled pages, for a log message the troubleshooting pages of bambulab. These adapters bring dozens of pages in several languages, and their reranker score beats the core documentation by more than the penalty of 2. The core documentation also appeared twice, as the German and the English copy of the same page.

Three rules for the general search, after the reranker:

- The documentation of an adapter the question does not name loses `IOB_RAG_ADAPTER_PENALTY` (5) instead of `CORE_BOOST` (2). Core adapters (`"topic": "adapter"` in `sources.json`: javascript, admin, simple-api, mcp) keep 2, because questions about scripts or the admin rarely name them. `rank_down` sources (js-controller) count as adapters.
- Of each such adapter only the first chunk stays in front; the others go behind all results.
- The same page in another language (`docs/de/x.md` after `docs/en/x.md`) goes behind the other results. This one also applies to the developer search.

Measured like the fix above: the live top 20 of 0.5.0 (2026-12-17), the penalty of 0.5.0 added back, the new rules applied with the functions of `search.py`. Rank 21 to 24 is missing, so the numbers after are a lower bound.

| set | hits@1 | hits@5 | MRR |
|---|---|---|---|
| release set, 30 questions | 21 → 22 | 27 → 27 | 0.765 → 0.797 |
| practice set, 65 questions | 28 → 32 | 43 → 52 | 0.504 → 0.593 |
| developer set, 15 questions (`topic: dev`, only the translation rule) | 3 → 3 | 13 → 13 | 0.390 → 0.412 |

On 10 questions where adapter manuals had come first (alias, reacting to a state change in a script, backup, in English, German and Russian), hits@1 rose from 1 to 5. Four questions lost a rank: "Cannot find js-controller" 2 → 3, a Grafana geomap panel 0 → 1, VIS widgets with missing datapoints 3 → 4 and a backup question in Russian 1 → 2.

Rejected on the same data:

- A penalty of 4 to 6 for every adapter including javascript and admin: script questions whose answer is the manual of the javascript adapter lost their hit, e.g. getState 5 → 9.
- A penalty of 6: release hits@1 21.
- Only one chunk per page, also from the same file, instead of only one language per page: practice MRR 0.595, as good as 0.593, but it hides the second chunk of the page that holds the answer.

The practice set counts a hit per file, so pushing a second copy of the same page down helps the numbers by itself. The gain at hits@1 (practice 28 → 32, release 21 → 22) does not depend on that.

`eval/questions-dev.jsonl` (15 questions, `"topic": "dev"`) measures the developer search; it needs an index with topics.

Still to measure: size of a typical daily change set and the time of an incremental run on the CPU.

The timer runs daily (00:10) since 0.5.0, so merged knowledge is searchable the next day. An incremental run fetches only repositories with a new commit and embeds only changed chunks; the first run after adding sources embeds all their chunks once (on the CPU about one second per chunk).

## Knowledge base and proposals

[ioBroker/ai-knowledge](https://github.com/ioBroker/ai-knowledge) is a source like any other (`community: true` in `sources.json`). It has to exist before a build with this `sources.json`: a hand-made source that cannot be cloned stops the build.

Agents without a GitHub account propose entries through the MCP tool `propose_knowledge` or `POST /knowledge/proposals`. The server checks a proposal and opens a pull request through a bot account; a maintainer reviews and merges it. To turn it on, put into `/etc/default/iobroker-rag` (owner `root:rag`, mode 640, see above):

    IOB_RAG_WRITE_TOKENS=alice:<32 random hex>,ci-agent:<32 random hex>
    IOB_RAG_GITHUB_TOKEN=<classic token of the bot, scope public_repo>
    IOB_RAG_KNOWLEDGE_FORK=<bot>/ai-knowledge

Give every contributor or agent its own token (`openssl rand -hex 32`): its name appears in the pull request, and removing the pair revokes it. Each token may open 20 pull requests a day (`IOB_RAG_PROPOSALS_PER_DAY`). A write token also reads when `IOB_RAG_TOKEN` is set.

The bot needs a fork of the knowledge base and a token that may push to the fork and open pull requests in `ioBroker/ai-knowledge`; it needs no rights in the ioBroker organization. A fine-grained token covers the repositories of one owner only, so use a classic token of the bot account with the scope `public_repo`. That token can push to every public repository the account can write to, so use a dedicated account that owns nothing but its fork of `ai-knowledge`. Without `IOB_RAG_KNOWLEDGE_FORK` it pushes branches to the knowledge base itself and needs write access there; branch protection on `main` must then require a review.

`GET /health` reports `"proposals": true` when both variables are set.
