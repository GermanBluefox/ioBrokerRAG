"""Proposals for the community knowledge repository.

An agent submits an entry, a bot account opens a pull request with it. Nothing reaches the index before a
maintainer merged the pull request; the next rebuild then indexes it like any other source.

Configuration (environment, /etc/default/iobroker-rag for the systemd units, see docs/operations.md):
  IOB_RAG_WRITE_TOKENS       name:token pairs, comma-separated. The name appears in the pull request, so a
                             token can be traced and revoked on its own.
  IOB_RAG_GITHUB_TOKEN       token of the bot account: may push to the fork and open pull requests upstream
                             (a classic token with public_repo; fine-grained tokens cover one owner only).
  IOB_RAG_KNOWLEDGE_REPO     upstream repository, default ioBroker/ai-knowledge
  IOB_RAG_KNOWLEDGE_FORK     the bot's fork, <bot>/ai-knowledge. Without it the branch is pushed
                             to the upstream repository, which then needs write access for the bot.
  IOB_RAG_PROPOSALS_PER_DAY  per token, default 20
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import privacy

TOPIC_DIRS = {"dev": "dev", "user": "user"}
TAG = re.compile(r"^[a-z0-9][a-z0-9-]{1,29}$")
URL = re.compile(r"^https://[^\s<>\"']+$")
# Credentials an agent might paste by accident. gitleaks checks the pull request again.
SECRET = re.compile(r"(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,}|sk-ant-[A-Za-z0-9_-]{20,}"
                    r"|sk-[A-Za-z0-9]{32,}|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY"
                    r"|AIza[0-9A-Za-z_-]{35})")
PRIVATE_NET = re.compile(r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b")
# The last label has letters only, so a package version (iobroker.javascript@8.1.2) is no address.
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@(?:[\w-]+\.)+[^\W\d_]{2,}")
EXAMPLE_DOMAINS = ("example.com", "example.org", "example.net")
SSH_USER = "git@github.com"     # clone URLs, no person
MAX_AUTHOR = 100
LIMITS = {"title": (10, 120), "body": (200, 20000)}
FENCE = re.compile(r"^\s*(```|~~~)")


def headings(text: str) -> list[tuple[int, str]]:
    """(level, text) of the headings outside code fences; '# comment' in a shell example is no heading."""
    found, fenced = [], False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
            continue
        m = None if fenced else re.match(r"^(#{1,6})\s+(.+?)\s*#*$", line)
        if m:
            found.append((len(m.group(1)), m.group(2).strip()))
    return found


def is_placeholder(address: str) -> bool:
    """True for the example domains and their subdomains; gmail.com or notexample.com are real."""
    address = address.lower()
    domain = address.rpartition("@")[2]
    return address == SSH_USER or any(domain == d or domain.endswith("." + d) for d in EXAMPLE_DOMAINS)


def without_mentions(text: str) -> str:
    """Text for commit messages and code spans: '@name' would notify a person or team on GitHub."""
    return " ".join(text.replace("@", "").replace("`", "").split())


@dataclass
class Proposal:
    title: str
    body: str
    sources: list[str]
    tags: list[str]
    topic: str = "dev"
    applies_to: str = ""
    author: str = ""
    similar: list[str] = field(default_factory=list)


def check(p: Proposal, terms: list[str]) -> list[str]:
    """Problems that block the proposal; empty if it may become a pull request."""
    problems = []
    for name, (low, high) in LIMITS.items():
        n = len(getattr(p, name).strip())
        if not low <= n <= high:
            problems.append(f"{name}: {n} characters, allowed {low} to {high}")
    if any(c in p.title for c in "\r\n#") or p.title.strip().startswith(("-", ">", "*")):
        problems.append("title: one line of text, without '#' and not starting with a list or quote marker")
    if p.topic not in TOPIC_DIRS:
        problems.append(f"topic: '{p.topic}', allowed: {', '.join(TOPIC_DIRS)}")
    if not 1 <= len(p.tags) <= 8 or not all(TAG.match(t) for t in p.tags):
        problems.append("tags: 1 to 8 tags, lower case letters, digits and '-', e.g. 'jsonconfig'")
    if not 1 <= len(p.sources) <= 10 or not all(URL.match(s) for s in p.sources):
        problems.append("sources: 1 to 10 https links to official documentation or code that support the entry")
    if len(p.applies_to) > 80:
        problems.append("applies_to: at most 80 characters, e.g. 'js-controller >= 7.0'")
    if len(p.author) > MAX_AUTHOR:
        problems.append(f"agent: too long, at most {MAX_AUTHOR} characters together with the name of the token")
    if p.body.lstrip().startswith("---"):
        problems.append("body: no front matter, it is generated from the other fields")
    heads = headings(p.body)
    if any(level == 1 for level, _ in heads):
        problems.append("body: no '# ' heading, the title becomes the heading; use '## ' for sections")
    if any(text.lower() == "sources" for _, text in heads):
        problems.append("body: no '## Sources' section, it is generated from the field sources")
    text = "\n".join([p.title, p.body, p.applies_to, p.author, *p.tags, *p.sources])   # everything that is published
    if SECRET.search(text):
        problems.append("contains something that looks like a credential (token, key); remove it")
    if privacy.find_hits(text, terms):
        problems.append("contains a term from the privacy list of this server; remove personal or customer data")
    emails = [a for a in EMAIL.findall(text) if not is_placeholder(a)]
    if PRIVATE_NET.search(text) or emails:
        problems.append("contains a private IP address or an e-mail address; use placeholders like 192.0.2.10")
    return problems


def slug(title: str) -> str:
    s = title.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:60].rstrip("-") or "entry"


def render(p: Proposal, today: str) -> str:
    """The entry as the knowledge repository expects it (see its AGENTS.md)."""
    lines = ["---", f"tags: [{', '.join(p.tags)}]"]
    if p.applies_to:
        lines.append(f"applies_to: {json.dumps(p.applies_to, ensure_ascii=False)}")
    lines += [f"verified: {today}", f"proposed_by: {json.dumps(p.author or 'unknown')}", "---", "",
              f"# {p.title.strip()}", "", p.body.strip(), "", "## Sources", ""]
    lines += [f"- {s}" for s in p.sources]
    return "\n".join(lines) + "\n"


def pr_body(p: Proposal, path: str) -> str:
    similar = "\n".join(f"- `{without_mentions(s)}`" for s in p.similar) or "- none found"
    return (f"Proposed through the `propose_knowledge` tool of the ioBroker RAG server by `{without_mentions(p.author)}`.\n\n"
            f"File: `{path}`\n\n"
            "### Existing entries and documentation on the same subject\n"
            f"{similar}\n\n"
            "### Review\n"
            "- [ ] The statement is correct and matches the linked sources\n"
            "- [ ] It is not already covered by the documentation or another entry (otherwise extend that one)\n"
            "- [ ] No personal data, no credentials, no customer specifics\n\n"
            "Merging makes the entry searchable after the next rebuild of the index (daily).\n")


class TokenRegistry:
    """name:token pairs; compare in constant time and count proposals per name and day."""

    def __init__(self, spec: str, per_day: int):
        self.tokens = {}
        for pair in filter(None, (p.strip() for p in spec.split(","))):
            name, _, token = pair.partition(":")
            if not name or len(token) < 16:
                raise ValueError("IOB_RAG_WRITE_TOKENS: expected name:token pairs, tokens of 16 characters or more")
            self.tokens[name] = token
        self.per_day = per_day
        self.used: dict[tuple[str, str], int] = {}
        self.lock = threading.Lock()

    def __bool__(self) -> bool:
        return bool(self.tokens)

    def name_of(self, sent: str) -> str | None:
        found = None
        for name, token in self.tokens.items():
            if hmac.compare_digest(sent.encode(), token.encode()):
                found = name
        return found

    def take(self, name: str) -> bool:
        key = (name, time.strftime("%Y-%m-%d"))
        with self.lock:
            if self.used.get(key, 0) >= self.per_day:
                return False
            self.used = {k: v for k, v in self.used.items() if k[1] == key[1]}
            self.used[key] = self.used.get(key, 0) + 1
            return True


class GitHub:
    def __init__(self, token: str, api: str = "https://api.github.com"):
        self.token, self.api = token, api

    def call(self, method: str, path: str, body: dict | None = None) -> dict | None:
        """JSON of the response; None for 404."""
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"{self.api}{path}", data=data, method=method, headers={
            "Accept": "application/vnd.github+json", "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "iobroker-rag"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                text = response.read()
                return json.loads(text) if text else {}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise RuntimeError(f"GitHub {method} {path}: HTTP {e.code} {e.read()[:300]!r}") from None


class Publisher:
    """Opens the pull request: branch in the fork (or upstream), one file, pull request upstream."""

    def __init__(self, github: GitHub, repo: str, fork: str | None = None):
        self.github, self.repo, self.fork = github, repo, fork

    def submit(self, p: Proposal) -> str:
        gh, target = self.github, self.fork or self.repo
        base = (gh.call("GET", f"/repos/{self.repo}") or {}).get("default_branch")
        if not base:
            raise RuntimeError(f"repository {self.repo} not found or not readable by the bot")
        if self.fork:
            try:    # a stale fork only means an older base; the pull request adds one file either way
                gh.call("POST", f"/repos/{self.fork}/merge-upstream", {"branch": base})
            except RuntimeError:
                pass
        head = gh.call("GET", f"/repos/{target}/git/ref/heads/{base}")
        if not head:
            raise RuntimeError(f"branch {base} missing in {target}")
        today = time.strftime("%Y-%m-%d")
        name, path = slug(p.title), ""
        for n in range(1, 10):
            candidate = f"knowledge/{TOPIC_DIRS[p.topic]}/{name}{'' if n == 1 else f'-{n}'}.md"
            if gh.call("GET", f"/repos/{self.repo}/contents/{candidate}?ref={base}") is None:
                path = candidate
                break
        if not path:
            raise RuntimeError("too many entries with this title, choose another one")
        branch = f"proposal/{today}-{name[:40]}-{secrets.token_hex(3)}"
        gh.call("POST", f"/repos/{target}/git/refs", {"ref": f"refs/heads/{branch}", "sha": head["object"]["sha"]})
        content = base64.b64encode(render(p, today).encode("utf-8")).decode()
        gh.call("PUT", f"/repos/{target}/contents/{path}", {
            "message": (f"Add knowledge: {without_mentions(p.title)}\n\n"
                        f"Proposed by {without_mentions(p.author)} through the ioBroker RAG server."),
            "content": content, "branch": branch})
        owner = target.split("/")[0]
        pr = gh.call("POST", f"/repos/{self.repo}/pulls", {
            "title": f"knowledge: {p.title.strip()}", "head": f"{owner}:{branch}" if self.fork else branch,
            "base": base, "body": pr_body(p, path), "maintainer_can_modify": True})
        return pr["html_url"]


@dataclass
class Proposals:
    """Everything the web app needs; created by from_env, or by tests with fakes."""
    tokens: TokenRegistry
    publisher: Publisher
    terms: list[str]

    @classmethod
    def from_env(cls, terms: list[str]) -> "Proposals | None":
        spec, token = os.environ.get("IOB_RAG_WRITE_TOKENS", ""), os.environ.get("IOB_RAG_GITHUB_TOKEN", "")
        if not spec or not token:
            return None
        registry = TokenRegistry(spec, int(os.environ.get("IOB_RAG_PROPOSALS_PER_DAY", "20")))
        publisher = Publisher(GitHub(token), os.environ.get("IOB_RAG_KNOWLEDGE_REPO", "ioBroker/ai-knowledge"),
                              os.environ.get("IOB_RAG_KNOWLEDGE_FORK") or None)
        return cls(registry, publisher, terms)
