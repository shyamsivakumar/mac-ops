"""Pure Tier-0 GitHub CLI argv tables, tokenizer, and HTTP header/pagination parsers."""
from __future__ import annotations

from collections.abc import Sequence
import json, re

COLLECTION_ROUTES: tuple[str, ...] = (
    r"repos/[^/]+/[^/]+/(?:issues|pulls|commits|branches|tags|releases|labels|milestones|events|contributors|collaborators|forks|stargazers|subscribers|topics|environments|deployments|comments|statuses|check-runs|actions/runs|actions/workflows)",
    r"repos/[^/]+/[^/]+/(?:issues|pulls)/\d+/(?:comments|events|labels|timeline|files|reviews|commits|statuses|check-runs|requested_reviewers)",
    r"repos/[^/]+/[^/]+/commits/[^/]+/(?:statuses|check-runs|comments)",
    r"search/(?:issues|repositories|users|commits|code|topics)",
    r"(?:orgs|users)/[^/]+/(?:repos|members|teams|events|followers)",
)
IMMUTABLE_TTL: int = 30 * 24 * 3600
SHA: str = r"[0-9a-f]{40}"
IMMUTABLE_ROUTES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (rf"repos/[^/]+/[^/]+/git/trees/{SHA}", ("", "recursive=1")),
    (rf"repos/[^/]+/[^/]+/compare/{SHA}\.\.\.{SHA}", ("",)),
    (r"repos/[^/]+/[^/]+/contents/[^?]+", (f"ref={SHA}",)),
)
READ_COMMANDS: tuple[tuple[str, str], ...] = (
    ("pr", "list"), ("issue", "list"), ("label", "list"), ("repo", "list"), ("release", "list"), ("run", "list"),
    ("workflow", "list"), ("cache", "list"), ("gist", "list"), ("project", "list"), ("org", "list"), ("search", "search"),
)
CREDENTIAL_FLAGS: tuple[str, ...] = ("--show-token",)
CACHEABLE_COMMANDS: tuple[str, ...] = tuple(verb for _group, verb in READ_COMMANDS)
GROUPS: tuple[str, ...] = (
    "pr", "issue", "repo", "label", "release", "run", "workflow", "gist", "cache", "auth",
    "secret", "variable", "ruleset", "project", "org", "codespace", "extension", "api", "search",
)
SEARCH, CORE, GRAPHQL = "search", "core", "graphql"
REST_GROUPS: tuple[str, ...] = (
    "run", "workflow", "cache", "release", "secret", "variable", "ruleset",
    "gist", "codespace", "attestation", "ssh-key", "gpg-key", "auth",
)
REPO_GRAPHQL_VERBS: tuple[str, ...] = ("list", "view")
REPO_REST_VERBS: tuple[str, ...] = (
    "clone", "create", "fork", "delete", "edit", "archive", "rename", "sync", "set-default",
)
GRAPHQL_GROUPS: tuple[str, ...] = ("pr", "issue", "project", "label", "org")
VALUE_FLAGS: tuple[str, ...] = (
    "-X", "--method", "-H", "--header", "-f", "-F", "--field", "--raw-field",
    "--input", "-q", "--jq", "-t", "--template", "--cache", "--hostname",
)
BODY_FLAGS: tuple[str, ...] = ("-f", "-F", "--field", "--raw-field", "--input")
KNOWN_FLAGS: tuple[str, ...] = (
    "-X", "--method", "-H", "--header", "-f", "-F", "--field", "--raw-field", "--input",
    "-q", "--jq", "-t", "--template", "--cache", "--hostname", "--paginate", "--slurp",
    "--include", "-i", "--silent", "--verbose", "-v", "--raw", "--graphql", "-p", "--preview",
)
OUTPUT_FILTER_FLAGS: tuple[str, ...] = ("-q", "--jq", "-t", "--template", "--silent", "--verbose")
_HEADER_CANDIDATE: re.Pattern[str] = re.compile(r"(?m)^HTTP/[\d.]+\s+\d{3}[^\n]*\n(?:[^:\n]+:[^\n]*\n)*\n")
_GITHUB_HEADER: re.Pattern[str] = re.compile(r"(?im)^(?:x-github-|x-ratelimit-)")

def tokens(argv: Sequence[object] | None) -> list[tuple[str, str | None]]:
    words = [str(word) for word in (argv or [])[1:]]
    paired: list[tuple[str, str | None]] = []
    index = 0
    while index < len(words):
        word = words[index]
        if word in VALUE_FLAGS and index + 1 < len(words):
            paired.append((word, words[index + 1]))
            index += 2
        else:
            paired.append((word, None))
            index += 1
    return paired

def significant(argv: Sequence[object] | None) -> list[str]:
    return [word for word, _value in tokens(argv)]

def has_body(argv: Sequence[object] | None) -> bool:
    return any(
        word in BODY_FLAGS or word.startswith(("--field=", "--raw-field=", "--input="))
        or (len(word) > 2 and word.startswith(("-f", "-F")))
        for word in significant(argv)
    )

def _endpoint(argv: Sequence[object] | None) -> str:
    pairs = tokens(argv)
    return next((w for w, _ in pairs[1:] if not w.startswith("-")), "") if pairs and pairs[0][0] == "api" else ""

def _is_gh(argv: Sequence[object] | None) -> bool:
    return bool(argv and str(argv[0]).rsplit("/", 1)[-1] == "gh")

def _has_flag(argv: Sequence[object] | None, name: str) -> bool:
    prefix = name + "="
    return any(
        word == name or (word.startswith(prefix) and word[len(prefix):].strip().lower() in ("1", "true", "yes", "on"))
        for word in (str(token) for token in (argv or [])[1:])
    )

def _split_headers(text: str) -> tuple[str, str]:
    match = re.search(r"\r?\n\r?\n", text)
    return ("", text) if not match else (text[:match.start()], text[match.end():])

def _status(headers: str | None) -> int | None:
    codes = re.findall(r"(?m)^HTTP/[\d.]+\s+(\d{3})", headers or "")
    return int(codes[-1]) if codes else None

def _per_page(argv: Sequence[object] | None) -> int:
    match = re.search(r"[?&]per_page=(\d+)", _endpoint(argv))
    return int(match.group(1)) if match else 30

def _header_blocks(text: str | None) -> list[re.Match[str]]:
    return [match for match in _HEADER_CANDIDATE.finditer(text or "") if _GITHUB_HEADER.search(match.group(0))]

def status_lines(text: str | None) -> int:
    return len(_header_blocks(text))

def strip_headers(text: str | None) -> str:
    raw, position, kept = text or "", 0, []
    for block in _header_blocks(raw):
        kept.append(raw[position:block.start()])
        position = block.end()
    return "".join((*kept, raw[position:]))

def requests(argv: Sequence[object] | None, stdout: str | None, floor: bool = True) -> int:
    if not _is_gh(argv): return 0
    words = significant(argv)
    if not _has_flag(argv, "--paginate") or not words or words[0] != "api":
        return 1 if floor else 0
    if _has_flag(argv, "--slurp"):
        try: pages: object = json.loads((stdout or "").strip() or "[]")
        except ValueError: pages = None
        if isinstance(pages, list): return max(1, len(pages)) if floor else len(pages)
    decoder, text, count, index = json.JSONDecoder(), (stdout or "").strip(), 0, 0
    while index < len(text):
        try: _, end = decoder.raw_decode(text, index)
        except ValueError: break
        count, index = count + 1, end
        while index < len(text) and text[index].isspace(): index += 1
    return max(1, count) if floor else count
