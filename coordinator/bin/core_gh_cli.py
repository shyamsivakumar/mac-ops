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

SINGLE_OBJECT_ROUTES: tuple[str, ...] = (r"repos/[^/]+/[^/]+/(?:issues|pulls)/\d+", r"repos/[^/]+/[^/]+/git/ref/.+")

def endpoint(argv: Sequence[object] | None) -> str:
    pairs = tokens(argv)
    return next((w for w, _ in pairs[1:] if not w.startswith("-")), "") if pairs and pairs[0][0] == "api" else ""
_endpoint = endpoint

def _is_gh(argv: Sequence[object] | None) -> bool:
    return bool(argv and str(argv[0]).rsplit("/", 1)[-1] == "gh")

def has_flag(argv: Sequence[object] | None, name: str, short: str | None = None) -> bool:
    flags = (name, short) if short else (name,)
    return any(w == f or (w.startswith(f + "=") and w.split("=", 1)[1].strip().lower() in ("1", "true", "yes", "on"))
               for w in (str(t) for t in (argv or [])[1:]) for f in flags)
_has_flag = has_flag
def paginated(argv: Sequence[object] | None) -> bool: return has_flag(argv, "--paginate")
def include_requested(argv: Sequence[object] | None) -> bool: return has_flag(argv, "--include", "-i")

def verb(argv: Sequence[object] | None) -> str:
    words = [str(w) for w in (argv or [])[1:]]
    if not words: return ""
    if words[0] in (SEARCH, "api"): return words[0]
    return words[1] if words[0] in GROUPS and len(words) > 1 else words[0]

def graphql_operation(argv: Sequence[object] | None) -> str:
    words = [str(w) for w in (argv or [])[1:]]
    for i, word in enumerate(words[:-1]):
        if word in BODY_FLAGS and words[i + 1].startswith("query="):
            m = re.search(r"\b(?:query|mutation)\s+(\w+)", words[i + 1])
            return m.group(1) if m else ""
    return ""

def route(argv: Sequence[object] | None) -> str:
    words = [str(w) for w in (argv or [])[1:]]
    if not words: return ""
    if words[0] != "api": return " ".join(words[:2]) if words[0] in GROUPS and len(words) > 1 else words[0]
    segs = endpoint(argv).lstrip("/").split("?", 1)[0].split("/")
    head = segs[0]
    tpl = "/".join("*" if (s.isdigit() or re.fullmatch(r"[0-9a-f]{7,40}", s) is not None
                           or (i in (1, 2) and head == "repos") or (i == 1 and head in ("orgs", "users"))) else s
                   for i, s in enumerate(segs))
    op = graphql_operation(argv) if tpl == GRAPHQL else ""
    return f"{tpl} {op}" if op else tpl

def unknown_short_flag(argv: Sequence[object] | None) -> bool:
    return any(w.startswith("-") and not w.startswith("--") and w not in KNOWN_FLAGS and any(c in w[1:] for c in ("X", "f", "F"))
               for w in (str(t) for t in (argv or [])[1:]))

def method(argv: Sequence[object] | None) -> str:
    named: str | None = None
    for w, v in tokens(argv):
        if w.startswith("--method="): named = w.split("=", 1)[1]
        elif w in ("-X", "--method"): named = v if v is not None else ""
        elif w.startswith("-") and not w.startswith("--") and "X" in w[1:]: named = w.split("X", 1)[1] or ""
    return named.strip().upper() if named is not None else ("POST" if has_body(argv) else "GET")

def resource(argv: Sequence[object] | None) -> str:
    words = [str(w) for w in (argv or [])[1:]]
    if not words: return CORE
    head = words[0]
    if head == SEARCH: return SEARCH
    if head == "api":
        path = endpoint(argv).lstrip("/")
        return SEARCH if path.split("/", 1)[0] == SEARCH else (GRAPHQL if path == GRAPHQL else CORE)
    if head == "repo":
        sub = verb(argv)
        return GRAPHQL if sub in REPO_GRAPHQL_VERBS else (CORE if sub in REPO_REST_VERBS else "other")
    if head in REST_GROUPS: return CORE
    if head in ("issue", "pr"): return GRAPHQL if verb(argv) in ("list", "view", "status") else "other"
    return GRAPHQL if head in GRAPHQL_GROUPS else "other"

def immutable(argv: Sequence[object] | None) -> bool:
    path = endpoint(argv)
    if not path or method(argv) != "GET": return False
    target, _, query = path.lstrip("/").partition("?")
    return any(re.fullmatch(pat, target.rstrip("/")) and any(re.fullmatch(q, query) for q in qs) for pat, qs in IMMUTABLE_ROUTES)

def filtered(argv: Sequence[object] | None) -> bool:
    if has_flag(argv, "--silent") or has_flag(argv, "--verbose"): return True
    return any(w in OUTPUT_FILTER_FLAGS or w.startswith(("--jq=", "--template=", "-q=")) or (len(w) > 2 and w.startswith(("-q", "-t")))
               for w in significant(argv))

def _split_headers(text: str) -> tuple[str, str]:
    match = re.search(r"\r?\n\r?\n", text)
    return ("", text) if not match else (text[:match.start()], text[match.end():])

def _status(headers: str | None) -> int | None:
    codes = re.findall(r"(?m)^HTTP/[\d.]+\s+(\d{3})", headers or "")
    return int(codes[-1]) if codes else None
_last_status = _status

def _per_page(argv: Sequence[object] | None) -> int:
    match = re.search(r"[?&]per_page=(\d+)", endpoint(argv))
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

def _failed_request(argv: Sequence[object] | None, failed: bool, pages: int, header_blocks: bool = False, stdout: str = "") -> int:
    if not (failed and paginated(argv) and resource(argv) == CORE): return 0
    if header_blocks:
        st = _status(stdout)
        return 0 if st is not None and st >= 400 else 1
    return 1 if pages else 0

def settle(argv: Sequence[object] | None, stdout: str | None, headers_counted: bool, failed: bool = False) -> tuple[str, int]:
    text = stdout or ""
    if headers_counted:
        pages = status_lines(text)
        return strip_headers(text), max(1, pages + _failed_request(argv, failed, pages, True, text))
    if paginated(argv):
        if filtered(argv): return text, 1
        if include_requested(argv):
            pages = status_lines(text)
            return text, max(1, pages + _failed_request(argv, failed, pages, True, text))
    pages = requests(argv, text, floor=False)
    if filtered(argv) and paginated(argv): return text, 1 + _failed_request(argv, failed, pages)
    return text, max(1, pages + _failed_request(argv, failed, pages))

def pages_unknown(argv: Sequence[object] | None) -> bool:
    if not _is_gh(argv): return False
    words = significant(argv)
    if (words and words[0] != "api") or (paginated(argv) and filtered(argv)): return True
    return paginated(argv) and not has_flag(argv, "--slurp") and not include_requested(argv)

def classify(stderr: str) -> str:
    text = stderr.lower()
    if any(k in text for k in ("rate limit", "secondary rate", "abuse")) or ("403" in text and "limit" in text): return "rate_limit"
    if any(k in text for k in ("401", "bad credentials", "gh auth login", "not logged in", "authentication", "requires authentication")): return "auth"
    if any(k in text for k in ("error connecting", "no such host", "dial tcp", "network", "timeout", "tls", "connection")): return "offline"
    return "error"
