"""Proposals for the knowledge base: checks, rendering, tokens, the GitHub flow and the REST and MCP entry points."""
import base64
import json

import pytest
from fastapi.testclient import TestClient

from iobroker_rag import proposals
from iobroker_rag.app import create_app

from .test_api import MCP_HEADERS, FakeIndex, FakeSearcher

TOKEN = "t" * 24
BODY = ("Texts of jsonConfig are looked up in admin/i18n/<lang>.json when the key is not found the text is shown as "
        "it is. Run `npm run translate` after adding a key, otherwise only English is there.\n\n## Example\n\n"
        "```json\n{\"label\": \"apiKey\"}\n```\n")


def good(**changes) -> proposals.Proposal:
    data = dict(title="jsonConfig labels are translation keys", body=BODY,
                sources=["https://github.com/ioBroker/ioBroker.admin/blob/master/packages/jsonConfig/README.md"],
                tags=["jsonconfig", "i18n"], topic="dev", applies_to="admin >= 7.0", author="alice")
    data.update(changes)
    return proposals.Proposal(**data)


def test_check_accepts_a_good_proposal():
    assert proposals.check(good(), []) == []


@pytest.mark.parametrize("changes, word", [
    ({"title": "short"}, "title"),
    ({"title": "two lines\n# injected heading"}, "title"),
    ({"body": "too short"}, "body"),
    ({"body": "# Heading\n\n" + BODY}, "'# ' heading"),
    ({"body": "---\ntags: [x]\n---\n" + BODY}, "front matter"),
    ({"body": BODY + "\n## Sources\n\n- https://x.org"}, "Sources"),
    ({"topic": "misc"}, "topic"),
    ({"tags": []}, "tags"),
    ({"tags": ["Has Space"]}, "tags"),
    ({"sources": ["http://example.com/x"]}, "sources"),
    ({"sources": []}, "sources"),
    ({"body": BODY + "\ntoken ghp_" + "a" * 36}, "credential"),
    ({"body": BODY + "\n-----BEGIN RSA PRIVATE KEY-----"}, "credential"),
    ({"body": BODY + "\nMy server is at 192.168.1.20"}, "private IP"),
    ({"body": BODY + "\nWrite to max.mustermann@gmx.de"}, "e-mail"),
    ({"body": BODY + "\nCustomer Musterfirma uses it"}, "privacy list"),
])
def test_check_rejects(changes, word):
    problems = proposals.check(good(**changes), ["musterfirma"])
    assert len(problems) == 1 and word in problems[0], problems


def test_check_allows_comments_in_code_blocks():
    assert proposals.check(good(body=BODY + "\n```bash\n# install the adapter\nnpm i\n```\n"), []) == []


def test_check_allows_placeholder_addresses():
    assert proposals.check(good(body=BODY + "\nauthor@example.com, 192.0.2.10, `npm i @iobroker/testing`"), []) == []


@pytest.mark.parametrize("address", [
    "max.mustermann@gmail.com", "jane@hotmail.com", "x@googlemail.com", "x@mail.com", "x@web.de", "x@notexample.com",
    "jane@github.com", "1234+jane@users.noreply.github.com"])
def test_check_rejects_real_addresses(address):
    problems = proposals.check(good(body=f"{BODY}\nWrite to {address}."), [])
    assert len(problems) == 1 and "e-mail" in problems[0], problems


@pytest.mark.parametrize("text", [
    "me@example.com", "me@mail.example.org", "git@github.com:ioBroker/testing.git", "npm i iobroker.javascript@8.1.2",
    "npm i @iobroker/adapter-core@3.0.0-beta.1"])
def test_check_allows_placeholders_and_package_versions(text):
    assert proposals.check(good(body=f"{BODY}\n{text}"), []) == []


@pytest.mark.parametrize("leak, word", [
    ("max@web.de", "e-mail"), ("ghp_" + "a" * 36, "credential"), ("192.168.1.20", "private IP"),
    ("musterfirma", "privacy list")])
@pytest.mark.parametrize("name, value", [
    ("title", "Labels of {} are keys"), ("body", BODY + "\n{}"), ("applies_to", "admin {}"),
    ("author", "alice (Claude {})"), ("sources", ["https://example.com/{}"])])
def test_every_written_field_is_checked(name, value, leak, word):
    filled = [v.format(leak) for v in value] if isinstance(value, list) else value.replace("{}", leak)
    problems = proposals.check(good(**{name: filled}), ["musterfirma"])
    assert len(problems) == 1 and word in problems[0], problems


def test_tags_are_checked_against_the_privacy_list():
    problems = proposals.check(good(tags=["musterfirma"]), ["musterfirma"])
    assert len(problems) == 1 and "privacy list" in problems[0], problems


def test_check_limits_the_author():
    problems = proposals.check(good(author="a" * 101), [])
    assert len(problems) == 1 and "agent" in problems[0], problems


def test_slug_and_render():
    assert proposals.slug("Wie übersetze ich jsonConfig-Texte?") == "wie-uebersetze-ich-jsonconfig-texte"
    assert proposals.slug("???") == "entry"
    text = proposals.render(good(), "2026-12-16")
    assert text.startswith('---\ntags: [jsonconfig, i18n]\napplies_to: "admin >= 7.0"\nverified: 2026-12-16\n'
                           'proposed_by: "alice"\n---\n\n# jsonConfig labels are translation keys\n')
    assert text.endswith("## Sources\n\n- https://github.com/ioBroker/ioBroker.admin/blob/master/packages/jsonConfig/README.md\n")


def test_tokens_are_named_and_limited_per_day():
    registry = proposals.TokenRegistry(f"alice:{TOKEN}, bob:{'b' * 20}", per_day=2)
    assert registry.name_of(TOKEN) == "alice" and registry.name_of("b" * 20) == "bob" and registry.name_of("x") is None
    assert registry.take("alice") and registry.take("alice") and not registry.take("alice") and registry.take("bob")
    with pytest.raises(ValueError):
        proposals.TokenRegistry("alice:short", 1)
    assert not proposals.TokenRegistry("", 1)


class FakeGitHub:
    def __init__(self, existing=(), fail_sync=False):
        self.calls, self.existing, self.fail_sync = [], set(existing), fail_sync

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path == "/repos/ioBroker/ai-knowledge":
            return {"default_branch": "main"}
        if path.endswith("/merge-upstream") and self.fail_sync:
            raise RuntimeError("conflict")
        if "/git/ref/heads/" in path:
            return {"object": {"sha": "abc"}}
        if "/contents/" in path and method == "GET":
            return {} if path.split("/contents/")[1].split("?")[0] in self.existing else None
        if path.endswith("/pulls"):
            return {"html_url": "https://github.com/ioBroker/ai-knowledge/pull/7"}
        return {}


def test_publisher_opens_a_pull_request_from_the_fork():
    gh = FakeGitHub(existing={"knowledge/dev/jsonconfig-labels-are-translation-keys.md"}, fail_sync=True)
    url = proposals.Publisher(gh, "ioBroker/ai-knowledge", "bot/ai-knowledge").submit(good())
    assert url.endswith("/pull/7")
    put = next(c for c in gh.calls if c[0] == "PUT")
    assert put[1] == "/repos/bot/ai-knowledge/contents/knowledge/dev/jsonconfig-labels-are-translation-keys-2.md"
    assert "# jsonConfig labels" in base64.b64decode(put[2]["content"]).decode()
    ref = next(c for c in gh.calls if c[1].endswith("/git/refs"))
    assert ref[1] == "/repos/bot/ai-knowledge/git/refs" and ref[2]["sha"] == "abc"
    pr = gh.calls[-1]
    assert pr[1] == "/repos/ioBroker/ai-knowledge/pulls" and pr[2]["head"].startswith("bot:proposal/")
    assert pr[2]["base"] == "main" and "alice" in pr[2]["body"]


def test_publisher_without_fork_pushes_upstream():
    gh = FakeGitHub()
    proposals.Publisher(gh, "ioBroker/ai-knowledge").submit(good(topic="user"))
    put = next(c for c in gh.calls if c[0] == "PUT")
    assert put[1].startswith("/repos/ioBroker/ai-knowledge/contents/knowledge/user/")
    assert not any(c[1].endswith("/merge-upstream") for c in gh.calls)
    assert gh.calls[-1][2]["head"].startswith("proposal/")


def test_nothing_in_the_pull_request_mentions_anyone():
    gh = FakeGitHub()
    p = good(title="@iobroker/testing needs a harness", author="alice (`@ioBroker/maintainers`)",
             similar=["testing/README.md § `@iobroker/testing` setup (relevance 0.71)"])
    proposals.Publisher(gh, "ioBroker/ai-knowledge", "bot/ai-knowledge").submit(p)
    put, pr = next(c for c in gh.calls if c[0] == "PUT"), gh.calls[-1]
    assert "@" not in put[2]["message"] and "ioBroker/maintainers" in put[2]["message"]
    assert "`alice (ioBroker/maintainers)`" in pr[2]["body"]
    assert "- `testing/README.md § iobroker/testing setup (relevance 0.71)`" in pr[2]["body"]
    assert "@iobroker/testing needs a harness" in base64.b64decode(put[2]["content"]).decode()


class FakePublisher:
    def __init__(self):
        self.submitted = []

    def submit(self, p):
        self.submitted.append(p)
        return "https://github.com/ioBroker/ai-knowledge/pull/1"


@pytest.fixture
def setup():
    publisher = FakePublisher()
    knowledge = proposals.Proposals(proposals.TokenRegistry(f"alice:{TOKEN}", per_day=1), publisher, ["musterfirma"])
    searcher = FakeSearcher()
    with TestClient(create_app(FakeIndex(), searcher, None, frozenset({"ioBroker/ioBroker.docs"}), knowledge)) as c:
        yield c, publisher, searcher


REQUEST = {"title": "jsonConfig labels are translation keys", "body": BODY, "tags": ["jsonconfig"],
           "sources": ["https://github.com/ioBroker/ioBroker.admin"], "agent": "Claude Code,\nOpus"}


def test_rest_proposal_needs_a_write_token_and_respects_the_limit(setup):
    c, publisher, _ = setup
    assert c.post("/knowledge/proposals", json=REQUEST).status_code == 401
    assert c.post("/knowledge/proposals", json=REQUEST, headers={"Authorization": "Bearer wrong"}).status_code == 401
    auth = {"Authorization": f"Bearer {TOKEN}"}
    bad = c.post("/knowledge/proposals", json={**REQUEST, "body": "short"}, headers=auth)
    assert bad.status_code == 422 and "body" in bad.json()["detail"]
    ok = c.post("/knowledge/proposals", json=REQUEST, headers=auth)
    assert ok.status_code == 201 and ok.json()["pull_request"].endswith("/pull/1")
    assert ok.json()["similar"] == ["ioBroker.docs/docs/en/adapterref/iobroker.shelly/README.md § Setup (relevance 0.71)"]
    assert publisher.submitted[0].author == "alice (Claude Code, Opus)"     # the invalid one did not use the quota
    assert c.post("/knowledge/proposals", json=REQUEST, headers=auth).status_code == 429
    assert c.post("/knowledge/proposals", json={**REQUEST, "extra": 1}, headers=auth).status_code == 422


def test_agent_is_checked_before_anything_is_submitted(setup):
    c, publisher, _ = setup
    auth = {"Authorization": f"Bearer {TOKEN}"}
    # the agent used to be cut to 60 characters, which would hide the end of this address from the checks
    for agent, word in (("Claude " + "x" * 45 + " max@web.de", "e-mail"), ("y" * 200, "agent")):
        r = c.post("/knowledge/proposals", json={**REQUEST, "agent": agent}, headers=auth)
        assert r.status_code == 422 and word in r.json()["detail"]
    assert not publisher.submitted


def test_server_without_proposals():
    with TestClient(create_app(FakeIndex(), FakeSearcher())) as c:
        assert c.post("/knowledge/proposals", json=REQUEST).status_code == 404


def rpc(client, method, params=None, headers=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", json=body, headers={**MCP_HEADERS, **(headers or {})})


def test_mcp_tools_dev_search_and_proposal(setup):
    c, publisher, searcher = setup
    names = [t["name"] for t in rpc(c, "tools/list").json()["result"]["tools"]]
    assert names == ["search_iobroker_docs", "search_adapter_development", "propose_knowledge"]
    r = rpc(c, "tools/call", {"name": "search_adapter_development", "arguments": {"question": "io-package native"}})
    assert searcher.calls[-1][2] == ("dev",) and "community knowledge, reviewed" in json.dumps(r.json())
    args = {k: v for k, v in REQUEST.items() if k != "agent"}
    anonymous = rpc(c, "tools/call", {"name": "propose_knowledge", "arguments": args})
    assert "needs a write token" in json.dumps(anonymous.json()) and not publisher.submitted
    r = rpc(c, "tools/call", {"name": "propose_knowledge", "arguments": args}, {"Authorization": f"Bearer {TOKEN}"})
    assert "Pull request opened" in json.dumps(r.json()) and publisher.submitted[0].author == "alice"


def test_query_topic_and_community(setup):
    c, _, searcher = setup
    d = c.post("/query", json={"question": "jsonConfig", "topic": "dev"}).json()
    assert searcher.calls[-1][2] == ("dev",) and d["sources"][0]["community"] is True
    assert "community knowledge, reviewed" in d["context"]
    c.post("/query", json={"question": "jsonConfig"})
    assert searcher.calls[-1][2] is None
    assert c.post("/query", json={"question": "jsonConfig", "topic": "knowledge"}).status_code == 422


def test_write_token_also_reads_when_the_server_has_a_read_token(monkeypatch):
    monkeypatch.setenv("IOB_RAG_TOKEN", "r" * 20)
    knowledge = proposals.Proposals(proposals.TokenRegistry(f"alice:{TOKEN}", per_day=1), FakePublisher(), [])
    with TestClient(create_app(FakeIndex(), FakeSearcher(), None, frozenset(), knowledge)) as c:
        assert c.post("/query", json={"question": "abc"}).status_code == 401
        assert c.post("/query", json={"question": "abc"}, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
        assert c.post("/query", json={"question": "abc"}, headers={"Authorization": f"Bearer {'r' * 20}"}).status_code == 200


def test_instructions_ask_agents_to_share_verified_knowledge():
    from iobroker_rag.app import INSTRUCTIONS
    assert "github.com/ioBroker/ai-knowledge" in INSTRUCTIONS
    assert "propose_knowledge" in INSTRUCTIONS and "pull request" in INSTRUCTIONS
