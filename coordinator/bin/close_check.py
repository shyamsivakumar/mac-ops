"""The close checklist: what the coordinator reads before it closes a ticket.

Four items, each answered from the merged pull request and its ticket:

1. scope: every changed file is inside the ticket's stated scope.
2. proof file: the pull request carries its repo's own check evidence. In
   mac-ops that is a proof file (MO-1065), in strategy-replay-workbench a
   `success` `srw/agent-check` status on the head, elsewhere a
   `Builder check: PASS <head sha>` line in the pull request body.
3. checks: every check the mac-ops proof file lists is `passed`.
4. cost note: when the MO-1068 cost report exists, the pull request body
   carries a cost note.

A failing item sends the work back to its builder with the failing item
named, and leaves the ticket open. The checklist reads the merged pull
request through `gh`, so it answers from the same head the gate reviewed.
"""
import argparse
import fnmatch
import os
import re
import subprocess
import sys

# The modules below live next to this file. A caller that loads this file
# by path does not put that directory on the path.
_BIN_DIR = os.path.dirname(os.path.abspath(__file__))
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

import gate_policy
import gh_gateway
import prompt_paths
import proof_file

GH_TIMEOUT = 60
PROOF_NAME = proof_file.PROOF_NAME
MAC_OPS_REPO = "shyamsivakumar/mac-ops"
MAC_OPS_MODULE_REGISTRIES = frozenset({
    "coordinator/PARTS.md",
    "policy/fr_dp.json",
    "scripts/design_matrix.py",
})
SRW_REPO = "shyamsivakumar/strategy-replay-workbench"
SRW_CHECK_CONTEXT = "srw/agent-check"
MAC_OPS_CHECK_CONTEXT = "mo/agent-check"
REVERT_TITLE = re.compile(r"^Revert #([1-9][0-9]*)(?:$|[: ])")
FULL_SHA = re.compile(r"[0-9a-f]{40}")
CHECKED_COMMIT = re.compile(r"(?m)^Checked commit: `([0-9a-f]{40})`$")
COST_REPORT = "evidence/MO-1068/cost-report.md"
# A cost note carries a value: "Cost:" on its own is a label without a
# note, so it waives nothing.
COST_NOTE = re.compile(r"(?im)^[ \t>*-]*(cost|cost note|kosten)[ \t]*[:\-][ \t]*\S")
TICKET_KEY = re.compile(r"^([A-Za-z][A-Za-z0-9]*)-(\d+)\b")
ISSUE_REF = re.compile(r"(?:refs|fixes|closes|resolves)[ \t]+#(\d+)", re.IGNORECASE)
# A token is a whole path, never the tail of a longer one: the part of
# `~/Code/inbox/note.md` after the `~` or the `/` is not a path in this
# repository, so the character before a token may not continue a path.
_NOT_IN_PATH = r"(?<![A-Za-z0-9_.*~/\\-])"
# A path token keeps the slash a directory declaration ends with, so
# "In: src/" stays "src/" and bounds every path under it.
PATH_TOKEN = re.compile(_NOT_IN_PATH +
                        r"(?=[A-Za-z0-9_.*-]*/)[A-Za-z0-9_.*-]+(?:/[A-Za-z0-9_.*-]+)*/?")
# A bare file name is a token only when its extension is one this list
# knows: the list is what keeps prose such as "3.9" or "e.g." out of the
# tokens. It carries the document and source extensions a ticket can
# declare by name, so a new language is one entry here and one test.
# The name ends where it stops being that name: a dot that starts a longer
# extension (`Foo.swift.template`), a slash (`Foo.swift/assets/`) or a
# word character continues a different name, so neither is a boundary.
# A dot that ends a sentence is (`In: Foo.swift.`), because no extension
# starts after it.
_FILE_END = r"(?!\.[A-Za-z0-9])(?![A-Za-z0-9_/\\])"
FILE_TOKEN = re.compile(_NOT_IN_PATH + r"[A-Za-z0-9_.*-]+\.(?:py|js|mjs|cjs|json|md|sh|ts|tsx|jsx|yml|yaml|cfg|toml|txt|html|css|swift)" + _FILE_END)
# A URL is not a repository path, and a name inside one is not a file the
# ticket names: `https://example.org/?file=Foo.swift` names no file here.
# The address is read out of the text before tokens are, so a pasted link
# cannot hand out a permission it carries in its path or its query.
URL_SPAN = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://\S+")
DOCKERFILE_TOKEN = re.compile(_NOT_IN_PATH + r"Dockerfile(?:\.[A-Za-z0-9_-]+)?\b")


def token_text(text):
    """The ticket text with its URLs read out, so only names are left."""
    return URL_SPAN.sub(" ", text or "")

STANDING_INSTRUCTION = "Standing instruction"
OPEN_QUESTIONS = "Open questions and assumptions"

PASS = "pass"
FAIL = "fail"
SKIPPED = "skipped"

# The ticket template says whether its own tests may change. The clause is
# the ticket's statement, so it is the ticket that allows the change. The
# clause keeps its restriction: it lets a test change when the test pins
# what the change pins, never when the test is about something else.
# A ticket says whether its existing tests may change. Its clause keeps its
# restriction: a test may change as far as this needs, that is when the
# ticket names that test or when the test is the test of a file the change
# touches. No string ties a test to a change: a pull request can write the
# same string into an unrelated test and into a file it changed, and that
# proves nothing.


# A ticket states its scope in prose, and it can exclude as well as permit.
# "In: x. Out: y" says that y is not in scope, so the words after an "out"
# marker, and the words of a sentence that forbids a change, name what the
# ticket excludes. Those names are never permission.
SEGMENT = re.compile(r"(?i)\b(in|inside|out|out of scope|not in scope|excludes|except)\b\s*:")
OUT_MARKERS = ("out", "out of scope", "not in scope", "excludes", "except")
# A prohibition names a change it forbids: "must not change x", "do not
# touch x". A phrase that merely forbids something else, "never file
# follow-up issues", forbids no file and excludes nothing.
PROHIBITION = re.compile(r"(?i)\b(?:must not|do not|never)\s+"
                          r"(?:change|changes|changing|touch|touches|touching|edit|edits|editing|include|includes)\b")
WITHOUT_CLAUSE = re.compile(r"(?i)\bwithout\s+"
                            r"(?:change|changes|changing|touch|touches|touching|edit|edits|editing|include|includes)\b")
SENTENCE = re.compile(r";|\.\s")
# A Markdown heading opens a section, and a section states its own intent.
HEADING = re.compile(r"^[ \t]{0,3}(#{1,6})[ \t]*(.*)$")
# A heading that declares the scope of the change: the section under it is
# the ticket's declaration of what it changes.
SCOPE_HEADING = re.compile(r"(?i)^[*_ ]*scope\b")
# A heading that names only exclusions excludes what its section names.
EXCLUSION_HEADING = re.compile(
    r"(?i)^[*_ ]*(out|out of scope|not in scope|excludes?|non-goals?|except(?: for)?)[*_ :]*$")
CODE_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")


def markdown_section(body, name):
    if not isinstance(body, str):
        return None
    in_comment = False
    fence = None
    start = None
    level = 0
    content = []
    for index, line in enumerate(body.splitlines()):
        delimiter = CODE_FENCE.match(line)
        if fence is not None:
            if delimiter and delimiter[1].startswith(fence) and not delimiter[2].strip():
                fence = None
            continue
        if in_comment:
            _, end, line = line.partition("-->")
            if not end:
                continue
        line = re.sub(r"<!--.*?-->", "", line)
        line, comment, _ = line.partition("<!--")
        in_comment = bool(comment)
        delimiter = CODE_FENCE.match(line)
        if delimiter:
            fence = delimiter[1]
            continue
        heading = re.match(r"^ {0,3}(#{1,6})[ \t]+(.*)$", line)
        if heading:
            if start is not None and len(heading[1]) <= level:
                break
            title = re.sub(r"[ \t]+#+$", "", heading[2].strip()).rstrip(":").strip()
            if start is None and title.casefold() == name.casefold():
                start, level = index, len(heading[1])
                continue
        if start is not None:
            content.append(line)
    return None if start is None else (start, "\n".join(content).strip())


def _inline_code_spans(text):
    """CommonMark backtick code spans as half-open (start, end) offsets."""
    spans, i, n = [], 0, len(text)
    while i < n:
        if text[i] != "`":
            i += 1
            continue
        j = i
        while j < n and text[j] == "`":
            j += 1
        run, end, closed = j - i, j, None
        while end < n:
            pos = text.find("`", end)
            if pos < 0:
                break
            k = pos
            while k < n and text[k] == "`":
                k += 1
            if k - pos == run:
                closed = k
                break
            end = k
        if closed is not None:
            spans.append((i, closed))
            i = closed
        else:
            i = j
    return spans


def _in_spans(start, end, spans):
    return any(s < end and start < e for s, e in spans)


def _split_sentences(line):
    spans = _inline_code_spans(line)
    parts, pos = [], 0
    for m in SENTENCE.finditer(line):
        if not _in_spans(m.start(), m.end(), spans):
            parts.append(line[pos:m.start()])
            pos = m.end()
    parts.append(line[pos:])
    return parts


def scope_texts(body):
    """The ticket's permission text and the ticket's exclusion text.

    An "out" segment, a sentence that forbids a change, and the words
    after them are exclusions, and an exclusion holds to the end of its
    section: a Markdown list under an `Out of scope:` heading stays
    excluded, because the list continues the exclusion the heading began.
    A Markdown heading states its section's intent again, and an "in"
    marker states it inside a line, so the words after it are the
    declaration. When the ticket declares its scope, that declaration is
    the permission and the rest of the ticket is background.
    """
    declared = []
    plain = []
    exclusion = []
    kind = "plain"

    def append_raw(text, kind):
        if kind == "exclusion":
            exclusion.append(text)
        elif kind == "declared":
            declared.append(text)
        else:
            plain.append(text)

    def record(text, kind):
        """File one piece of text, and answer the kind it leaves behind."""
        if not text.strip():
            return kind
        spans = _inline_code_spans(text)
        if any(not _in_spans(m.start(), m.end(), spans) for m in PROHIBITION.finditer(text)):
            exclusion.append(text)
            return kind
        clause = None if kind == "exclusion" else next(
            (m for m in WITHOUT_CLAUSE.finditer(text) if not _in_spans(m.start(), m.end(), spans)), None)
        if clause:
            record(text[:clause.start()], kind)
            exclusion.append(text[clause.start():])
            return kind
        append_raw(text, kind)
        return kind

    # The sections that are open, each with the intent it carries. A
    # heading ends the sections at its level and deeper and opens one of
    # its own, and it keeps the intent of the section it sits in: a file
    # under "### Protected files" is still excluded by the
    # "## Out of scope" section around it, and a sibling heading restores
    # that section's intent rather than dropping it.
    sections = []
    fence = None
    for line in (body or "").splitlines():
        if fence is not None:
            close = CODE_FENCE.match(line)
            if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= fence[1] and not close.group(2).strip():
                fence = None
            else:
                append_raw(line, kind)
            continue
        opened = CODE_FENCE.match(line)
        if opened and not (opened.group(1)[0] == "`" and "`" in opened.group(2)):
            fence = (opened.group(1)[0], len(opened.group(1)))
            continue
        heading = HEADING.match(line)
        if heading:
            named = (heading.group(2) or "").strip()
            depth = len(heading.group(1))
            while sections and sections[-1][0] >= depth:
                sections.pop()
            enclosing = sections[-1][1] if sections else "plain"
            if EXCLUSION_HEADING.match(named):
                kind = "exclusion"
            elif SCOPE_HEADING.match(named):
                # A heading that declares the scope cannot lift the
                # exclusion of the section it sits in: the exclusion holds
                # until a sibling or a higher heading ends it.
                kind = "exclusion" if enclosing == "exclusion" else "declared"
            else:
                kind = enclosing
            sections.append((depth, kind))
        for sentence in _split_sentences(line):
            spans = _inline_code_spans(sentence)
            position = 0
            for match in SEGMENT.finditer(sentence):
                if _in_spans(match.start(), match.end(), spans):
                    continue
                kind = record(sentence[position:match.start()], kind)
                marker = match.group(1).lower()
                if marker in OUT_MARKERS:
                    kind = "exclusion"
                elif kind != "exclusion":
                    kind = "declared"
                # An inline marker cannot lift the exclusion of the
                # section it sits in: the exclusion holds until a sibling
                # or a higher heading ends it. The marker becomes the
                # intent of the section it is in, so a heading under that
                # section keeps it too.
                if sections:
                    sections[-1] = (sections[-1][0], kind)
                position = match.end()
            kind = record(sentence[position:], kind)
    # A ticket is judged by its declaration: the words after an "in"
    # marker, and the section under a heading that declares the scope.
    # The rest of the ticket is background, and a name in the background
    # does not widen the scope of the change the ticket asked for. A
    # ticket that declares no scope declares none that can be judged, so
    # the scope fails closed rather than fall back to the whole ticket.
    return "\n".join(declared), "\n".join(exclusion)


def strip_token(raw):
    return raw.lstrip("([").rstrip(".,;:)]")


def scope_tokens(body):
    """The files and paths the ticket permits.

    A ticket names its area in prose, so the tokens are the path-like
    words in the body: a path with a slash, or a file name with an
    extension. A name the ticket excludes is not a permission, so it is
    not a token.
    """
    permission, exclusion = scope_texts(body)
    excluded = exclusion_tokens(exclusion)
    tokens = set()
    text = token_text(permission)
    for match in PATH_TOKEN.finditer(text):
        token = strip_token(match.group(0))
        if token and "://" not in token:
            tokens.add(token)
    for match in FILE_TOKEN.finditer(text):
        tokens.add(strip_token(match.group(0)))
    for match in DOCKERFILE_TOKEN.finditer(text):
        tokens.add(strip_token(match.group(0)))
    return {token for token in tokens if not token_matches_any(token, excluded)}


DOTFILE_TOKEN = re.compile(_NOT_IN_PATH + r"\.[A-Za-z0-9][A-Za-z0-9._-]*\b")
EXT_EXCLUSION = re.compile(_NOT_IN_PATH + r"[A-Za-z0-9_.*-]+\.[A-Za-z][A-Za-z0-9_-]{0,15}" + _FILE_END)
BACKTICK_TOKEN = re.compile(r"`([^`\r\n]+)`")
BARE_EXCLUSION_FILE = re.compile(
    _NOT_IN_PATH + r"(?:Makefile|CODEOWNERS|README|LICENSE|CHANGELOG|Procfile|Gemfile|Brewfile|Rakefile|Justfile|Vagrantfile|Jenkinsfile|Tiltfile|NOTICE|CNAME)\b")
STANDALONE_EXCLUSION = re.compile(r"^[A-Za-z0-9_.@+\[\]()/*?-]+$")
EXCLUSION_NOOPS = frozenset({"none", "nothing", "tbd", "e.g", "i.e", "and", "or", "/"})


_REMOVE_BEFORE = re.compile(r"\b(?:deletes?|removes?|drops?)\s+(?:the\s+)?(?:files?\s+)?$", re.I)
_REMOVE_AFTER = re.compile(r"^\s+(?:is|are|was|were|will be)\s+(?:deleted|removed|dropped)\b", re.I)
_PATH_PART = r"[\w.@+()\[\]-]+"


def _provides_tokens(body):
    section = markdown_section(body, "Provides")
    if section is None:
        return set()
    paths = set()
    for line in section[1].splitlines():
        previous, removing = 0, False
        for start, end in _inline_code_spans(line):
            before = line[previous:start]
            removing = bool(_REMOVE_BEFORE.search(before)) or (
                removing and before.strip().casefold() in (",", "and", ", and")
            )
            previous = end
            if removing or _REMOVE_AFTER.match(line[end:]):
                continue
            token = line[start:end].strip("`").strip()
            path = token.removeprefix("./")
            if (path.startswith("-") or not re.fullmatch(fr"{_PATH_PART}(?:/{_PATH_PART})*", path)
                    or any(part in (".", "..") for part in path.split("/"))):
                continue
            paths.add(token)
    return paths


def exclusion_tokens(text):
    """The files and paths the ticket excludes."""
    tokens, prose_lines = set(), []
    text = token_text(text)

    def add(raw, quoted=False):
        token = raw.strip()
        if token and "://" not in token and (quoted or token.lower() not in EXCLUSION_NOOPS):
            tokens.add(token)

    for match in BACKTICK_TOKEN.finditer(text):
        add(match.group(1), quoted=True)
    for raw_line in BACKTICK_TOKEN.sub(" ", text).splitlines():
        remainder = []
        for part in re.sub(r"^\s*(?:[-*+]\s+)?", "", raw_line).strip().split(","):
            piece = part.strip()
            if len(piece) > 4 and piece[:2] == piece[-2:] and piece[:2] in ("**", "__"):
                piece = piece[2:-2].strip()
            piece = piece.rstrip(".,;:")
            if len(piece) > 2 and piece[0] == "(" and piece[-1] == ")":
                piece = piece[1:-1].strip()
            if piece and STANDALONE_EXCLUSION.fullmatch(piece):
                add(piece)
            elif part.strip():
                remainder.append(part)
        if remainder:
            prose_lines.append(",".join(remainder))
    prose = "\n".join(prose_lines)
    for pattern in (PATH_TOKEN, EXT_EXCLUSION, DOCKERFILE_TOKEN, DOTFILE_TOKEN, BARE_EXCLUSION_FILE):
        for match in pattern.finditer(prose):
            add(strip_token(match.group(0)))
    return tokens


def token_matches_any(token, tokens):
    """Does a token name another token?

    Two qualified paths are compared in full, because a path that carries
    its directory names one file: the exclusion `legacy/config.py` does
    not reach `src/config.py`. A bare name carries no directory, so it
    names any token that ends with it.
    """
    t_norm = re.sub(r"^(?:\./)+", "", token)
    for other in tokens:
        o_norm = re.sub(r"^(?:\./)+", "", other)
        if t_norm == o_norm:
            return True
        if "/" in token and "/" in other:
            continue
        if t_norm.rsplit("/", 1)[-1] == o_norm.rsplit("/", 1)[-1]:
            return True
    return False


def evidence_dir(proof_path):
    """The ticket's own evidence directory, read from its proof file path.

    The proof file of a ticket sits in `evidence/<KEY>-<issue>/`, so that
    directory holds the evidence of this ticket and nothing else. A pull
    request with no ticket has no such directory: its proof file sits at
    the default path, so that one file is all the evidence it can add.
    """
    if not proof_path or proof_path == proof_file.DEFAULT_PROOF:
        return ""
    return os.path.dirname(proof_path.rstrip("/"))


def in_evidence(path, evidence=""):
    """Is this file evidence of this ticket?

    Evidence travels with the change, but only the ticket's own evidence
    directory travels. A pull request scoped to one file can neither add
    nor overwrite another ticket's evidence and still pass the scope
    item.
    """
    directory = (evidence or "").rstrip("/")
    if not directory.startswith("evidence/"):
        return False
    return path.startswith(directory + "/")


def in_scope(path, tokens, changed=(), evidence=""):
    """Is one changed file inside the ticket's stated scope?

    A file is in scope when the ticket names it, names a directory that
    holds it, or names a glob that matches it. Evidence travels with the
    change, so a file under the ticket's own evidence directory is in
    scope. A test is in scope only when it tests a file the change
    touches: a test of something else is not part of this change, not
    even when the ticket says its existing tests may change.
    """
    base = os.path.basename(path)
    if in_evidence(path, evidence):
        return True, f"{path} is the ticket's evidence and travels with the change"
    for token in tokens:
        if token_matches(path, token):
            return True, f"{path} is named by {token}"
    if path.startswith("tests/"):
        # The inferred allowance reaches the test of a changed file, and
        # only a test file: a fixture or a helper that happens to carry
        # the name of the source is not part of the change.
        if not is_test_file(base):
            return False, ""
        stem = os.path.splitext(base)[0].removeprefix("test_")
        for other in named_sources(changed, tokens):
            other_stem = os.path.splitext(os.path.basename(other))[0]
            if stem == other_stem:
                return True, f"{path} tests {other}"
    return False, ""


def is_test_file(name):
    """Is this file a test of a module?

    A test file carries the test prefix and the test extension. A fixture
    or a helper that shares the name of a source file is not a test of
    it, so the inferred allowance does not reach it.
    """
    return name.startswith("test_") and name.endswith(".py")


def named_sources(changed, tokens=None):
    """The changed source files a test can tie to.

    A test ties to a source file, never to evidence and never to another
    test: a pull request can add an evidence file that carries the name
    of its own test, and that must not authorize the test change. A
    source file the ticket never names fails the scope item on its own,
    so tying to it grants nothing.
    """
    return [path for path in changed
            if not path.startswith("evidence/") and not path.startswith("tests/")]


def token_matches(path, token, *, match_dir=False):
    """Does a token name this file?

    A token names a file when it is the file, a directory that holds it,
    a glob that matches it, or the file's own name.
    """
    qualified = "/" in token
    target = token
    while target.startswith("./"):
        target = target[2:]
    base = os.path.basename(path)
    if path == target or (not qualified and base == target):
        return True
    if (qualified or match_dir) and target and path.startswith(target.rstrip("/") + "/"):
        return True
    if "*" in target or "?" in target:
        pattern = target.replace("[", "[[]")
        return fnmatch.fnmatchcase(path, pattern) or (not qualified and fnmatch.fnmatchcase(base, pattern))
    return False


def names_a_scope(tokens):
    """Does the ticket name something that bounds the scope?

    A file name, a path, or a glob. A path is a directory of the
    repository, and it bounds every changed file under it, so a ticket
    that declares a directory says where its change is and each changed
    path is checked against that boundary.
    """
    for token in tokens:
        if any(char in token for char in "*?["):
            return True
        if "/" in token:
            return True
        if FILE_TOKEN.fullmatch(token.rsplit("/", 1)[-1]):
            return True
        if DOCKERFILE_TOKEN.fullmatch(token.rsplit("/", 1)[-1]):
            return True
    return False


def _is_coordinator_bin_module(path):
    if not isinstance(path, str) or not path.startswith("coordinator/bin/"):
        return False
    name = path[len("coordinator/bin/"):]
    return bool(name) and "/" not in name and not name.startswith(".") and name.endswith(".py")


def item_scope(body, files, evidence="", error="", *, strict=True, added=(), repo=MAC_OPS_REPO):
    """Item 1: the diff stays inside the ticket's stated scope.

    The ticket is the only authority for the scope. A pull request cannot
    widen the scope of the ticket that asked for the change, so nothing in
    the pull request body is read here. In mac-ops (strict=True) every
    changed file must be named by the ticket or sit in its own evidence
    directory. Outside mac-ops (strict=False), explicit exclusions and
    unreadable diffs still block the close, while non-excluded companion
    files reviewed by the gate do not leave a merged ticket open.
    """
    if error:
        return {"item": "scope", "status": FAIL, "required": True, "unknown": True,
                "detail": ("the files of the pull request were not read to the end, so the scope "
                           f"cannot be judged: {error}")}
    permission, exclusion = scope_texts(body)
    excluded = exclusion_tokens(exclusion)
    blocked = [path for path in files if any(token_matches(path, token, match_dir=True) for token in excluded)]
    if blocked:
        return {"item": "scope", "status": FAIL, "required": True,
                "detail": "the ticket excludes it: " + ", ".join(sorted(blocked))}
    tokens = scope_tokens(body)
    if not tokens or not names_a_scope(tokens):
        if not strict:
            return {"item": "scope", "status": PASS, "required": True,
                    "detail": "no excluded files changed (product repo scope reviewed by gate)"}
        return {"item": "scope", "status": FAIL, "required": True,
                "detail": ("the ticket names no file in this repository, so the scope cannot be "
                           "judged: the ticket has to name the files it changes")}
    scope_set = set(files)
    registry_allowed = (
        strict
        and (repo or "").lower() == MAC_OPS_REPO.lower()
        and any(
            path in scope_set and _is_coordinator_bin_module(path) and in_scope(path, tokens, files, evidence)[0]
            for path in (added or ())
        )
    )
    test_changed = (
        [path for path in files if path not in MAC_OPS_MODULE_REGISTRIES
         or any(token_matches(path, token) for token in tokens)]
        if registry_allowed else files
    )
    outside = []
    for path in files:
        ok, _ = in_scope(path, tokens, test_changed, evidence)
        if not ok and not (registry_allowed and path in MAC_OPS_MODULE_REGISTRIES):
            outside.append(path)
    if outside:
        if not strict:
            return {"item": "scope", "status": PASS, "required": True,
                    "detail": ("no excluded files changed (product repo scope reviewed by gate; "
                               "additional files: " + ", ".join(sorted(outside)) + ")")}
        return {"item": "scope", "status": FAIL, "required": True,
                "detail": "outside the ticket's stated scope: " + ", ".join(sorted(outside))}
    return {"item": "scope", "status": PASS, "required": True,
            "detail": "every changed file is inside the ticket's stated scope"}


def changed_proof(files, proof_path):
    """Is the proof file part of this change?

    A proof file that is already on the base branch is an earlier run's
    proof. The checklist reads the proof of the change in front of it, so
    the path has to be among the files the pull request changes.
    """
    return proof_path in files


def item_proof(state, path, detail=""):
    """Item 2: the pull request carries a proof file."""
    if state == proof_file.FOUND:
        return {"item": "proof file", "status": PASS, "required": True, "detail": f"{path} is present"}
    if state == proof_file.MISSING:
        return {"item": "proof file", "status": FAIL, "required": True,
                "detail": detail or f"the pull request carries no proof file at {path}"}
    return {"item": "proof file", "status": FAIL, "required": True, "unknown": True,
            "detail": f"the proof file at {path} could not be read, so the checks are unproven"}


def latest_status(statuses, context):
    """The newest status of one context: GitHub lists the newest first."""
    for status in statuses:
        if status.get("context") == context:
            return status
    return None


def item_agent_check(repo, head, pr_body, statuses):
    if (repo or "").lower() == SRW_REPO.lower():
        status = latest_status(statuses, SRW_CHECK_CONTEXT)
        state = status.get("state") if status else "missing"
        return {"item": "proof file", "status": PASS if state == "success" else FAIL, "required": True,
                "detail": f"{SRW_CHECK_CONTEXT} is {state} on {head}"}
    line = f"Builder check: PASS {head}"
    found = any(row.strip() == line for row in (pr_body or "").splitlines())
    return {"item": "proof file", "status": PASS if found else FAIL, "required": True,
            "detail": (f"the pull request body has the line `{line}`" if found else
                       f"the pull request body has no line `{line}`")}


def item_checks_skipped(repo):
    return {"item": "checks", "status": SKIPPED, "required": False,
            "detail": f"the proof table is read for {MAC_OPS_REPO} only; {repo} has no proof table"}


# A Markdown cell holds a pipe that is written as \|, so a row is split on
# the pipes that are not escaped, and the escape is read back as a pipe.
PIPE_SPLIT = re.compile(r"(?<!\\)\|")
# The header of the proof table, cell for cell. A row that only starts
# like the header is a check, so the row that carries a failure can never
# be dropped as a header. The short header is the one an older proof file
# writes; the full header adds the detail the canonical template has.
PROOF_HEADERS = (("check", "command", "result"),
                 ("check", "command", "result", "detail"),
                 ("check", "command", "result", "detail", "seconds"))
# A check recorded outside the table: a name, a colon, and a result.
RESULT_LINE = re.compile(r"(?i)^(?:[-*+]\s+)?(?P<name>[^:]+?)\s*:\s*(?P<result>passed|failed|not run)\s*$")


def split_cells(line):
    r"""The cells of one table row.

    A command can hold a pipe, and a Markdown table writes that pipe as
    \|, so a row is split on the pipes that are not escaped and the
    escape is read back as the pipe it stands for.
    """
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    return [cell.strip().replace("\\|", "|") for cell in PIPE_SPLIT.split(inner)]

# #1782 folded the timed header into PROOF_HEADERS; lane_driver still names the revert set (main crash 2026-12-04).
REVERT_PROOF_HEADERS = PROOF_HEADERS


def proof_rows(text, *, headers=PROOF_HEADERS):
    """Every check the proof file lists, with the result it recorded.

    A row that stops short of its result cell is still a check the file
    lists, and it carries no result: the empty result is what makes it
    fail the item, so the row is never dropped. Only the table's own
    separator and header are not checks, and the header is recognized
    once as the whole header row: every cell of it, including the result
    and detail cells, has to read as the header. A row that only starts
    like the header is a check like any other, so a recorded failure
    cannot hide behind a name that reads like the header. The separator is recognized
    as the whole row too: a row that only its first cell marks as a
    separator is a check with a malformed name, and a malformed row is a
    row that blocks the close.
    """
    rows = []
    header_seen = False
    in_table = False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            in_table = False
            continue
        if "|" not in line:
            if in_table:
                # A line inside the table that is not a row is a malformed
                # row: dropping it would hide whatever it recorded.
                rows.append((line, ""))
                continue
            # A result written outside the table is a check too: "lane
            # selection: failed" records a failure, and dropping it would
            # report that every check passed.
            plain = RESULT_LINE.match(line)
            if plain:
                rows.append((plain.group("name").strip(), plain.group("result").lower()))
            continue
        cells = split_cells(line)
        if cells and all(cell and set(cell) <= set("-: ") for cell in cells):
            continue
        name = cells[0] if cells else ""
        if not header_seen and tuple(cell.lower() for cell in cells) in headers:
            header_seen = True
            in_table = True
            continue
        in_table = True
        result = cells[2].lower() if len(cells) > 2 else ""
        rows.append((name or "(unnamed row)", result))
    return rows


def item_checks(state, text, *, headers=PROOF_HEADERS):
    """Item 3: every check the proof file lists passed."""
    if state != proof_file.FOUND:
        item = {"item": "checks", "status": SKIPPED, "required": True,
                "detail": "there is no proof file to read"}
        if state != proof_file.MISSING:
            item["unknown"] = True
        return item
    rows = proof_rows(text, headers=headers)
    if not rows:
        return {"item": "checks", "status": FAIL, "required": True,
                "detail": "the proof file lists no check"}
    failed = [f"{name} ({result or 'no result recorded'})"
              for name, result in rows if result != "passed"]
    if failed:
        return {"item": "checks", "status": FAIL, "required": True,
                "detail": "the proof file lists a check that is not passed: " + ", ".join(failed)}
    return {"item": "checks", "status": PASS, "required": True,
            "detail": f"every one of the {len(rows)} checks the proof file lists passed"}


def item_cost(body, report_state, detail=""):
    """Item 4: a cost note, once the MO-1068 cost report exists.

    The lookup of the report has three answers, not two: the report
    exists, the report does not exist, or the lookup did not answer. A
    lookup that did not answer is not a confirmed absence, so the cost
    note cannot be waived and the item fails.
    """
    if report_state == "absent":
        return {"item": "cost note", "status": SKIPPED, "required": False,
                "detail": f"the MO-1068 cost report ({COST_REPORT}) does not exist yet"}
    if report_state == "unknown":
        return {"item": "cost note", "status": FAIL, "required": True, "unknown": True,
                "detail": (f"the lookup of the cost report did not answer, so the cost note "
                           f"cannot be confirmed: {detail}")}
    if COST_NOTE.search(body or ""):
        return {"item": "cost note", "status": PASS, "required": True,
                "detail": "the pull request body carries a cost note"}
    return {"item": "cost note", "status": FAIL, "required": True,
            "detail": "the cost report exists, but the pull request body carries no cost note"}


def checklist(body, pr_body, files, proof_state, proof_text, proof_path, report_state, report_detail="", proof_detail="", scope_files=None, scope_error="", repo_items=None, *, strict_scope=True, scope_override=None, pr_title="", added_files=(), repo=MAC_OPS_REPO):
    """The four items, in the order the checklist reads them.

    Outside mac-ops, repo_items is the (proof, checks) pair that replaces
    the two items read from the proof file.
    """
    proof_item, checks_item = repo_items or (item_proof(proof_state, proof_path, proof_detail),
                                             item_checks(proof_state, proof_text))
    scope = scope_override or item_scope(body, files if scope_files is None else scope_files,
                                         evidence_dir(proof_path), scope_error, strict=strict_scope,
                                         added=added_files, repo=repo)
    if scope_override is None and scope["status"] == PASS and pr_body is not None:
        instruction = markdown_section(body, STANDING_INSTRUCTION)
        if (instruction and f"'{OPEN_QUESTIONS}'" in instruction[1]
                and markdown_section(pr_body, OPEN_QUESTIONS) is None):
            scope = {"item": "scope", "status": FAIL, "required": True,
                     "detail": f"the pull request body is missing the '{OPEN_QUESTIONS}' section"}
    closing = gate_policy.partial_closing_refs(pr_body, pr_title)
    if closing:
        detail = (f"partial pull request uses GitHub auto-closing keyword(s): {', '.join(closing)} "
                  "(must use `Refs #N`, never closing keywords on a partial PR)")
        scope = dict(scope)
        if scope["status"] == FAIL:
            detail = f'{scope["detail"]}. {detail}'
        scope.update(status=FAIL, required=True, unknown=False, detail=detail)
    return [
        scope,
        proof_item,
        checks_item,
        item_cost(pr_body, report_state, report_detail),
    ]


def failures(items):
    """The items that fail."""
    return [item for item in items if item["status"] == FAIL]


def blocking(items):
    """The items that stop the close.

    A failure stops the close, and so does a check that could not be
    judged: an unknown scope or an unanswered lookup authorizes nothing.
    Only a requirement that does not exist yet, the cost note before the
    MO-1068 report lands, is skipped without blocking.
    """
    return [item for item in items
            if item["status"] == FAIL or (item["status"] == SKIPPED and item.get("required", True))]


def report(items, target=""):
    """The checklist as text, one line per item."""
    lines = [f"{item['item']}: {item['status']} - {item['detail']}" for item in items]
    stopped = blocking(items)
    lines.append(f"RESULT: {'FAIL' if stopped else 'PASS'}{(' ' + target) if target else ''}")
    return "\n".join(lines)


def gh_json(args, timeout=GH_TIMEOUT, *, optional=False, fresh=True):
    return gh_gateway.read_json(args, timeout=timeout, optional=optional, fresh=fresh)


def report_state(repo, ref):
    """Does the cost report exist, and did the lookup answer?

    Three answers: the report exists, the report does not exist, or the
    lookup did not answer. A timeout, a permission error and a GitHub
    service error are all the third one, and the third one is never a
    confirmed absence.
    """
    args = ["api", f"repos/{repo}/contents/{COST_REPORT}?ref={ref}"]
    try:
        result = gh_gateway.run(["gh", *args], timeout=GH_TIMEOUT, fresh=True)
    except subprocess.TimeoutExpired:
        return "unknown", f"the read timed out after {GH_TIMEOUT}s"
    except OSError as exc:
        return "unknown", str(exc)
    if result.returncode == 0:
        return "exists", ""
    error = result.stderr.strip()
    if "404" in error or "Not Found" in error:
        return "absent", error
    first = error.splitlines()[0] if error else f"gh exited {result.returncode}"
    return "unknown", first


# The pages of a pull request's files the checklist reads. A pull request
# with more files than a page holds would hide its last files from the
# scope, so the pages are read to the end.
FILE_PAGES = 30


def fetch_files(repo, pr, expected=None, *, added=None):
    """The files a pull request changes, and the path a rename came from.

    A rename has two paths: the file it came from and the file it is now.
    The scope is judged against both, so a rename cannot carry an
    out-of-scope file into an in-scope name.
    """
    changed = []
    scope = []
    error = ""
    for page in range(1, FILE_PAGES + 1):
        try:
            entries = gh_json(["api", f"repos/{repo}/pulls/{pr}/files?per_page=100&page={page}"])
        except RuntimeError as exc:
            # The pages were not read to the end, so the diff is not known:
            # the scope cannot be judged and the close is refused.
            error = str(exc)
            break
        if not isinstance(entries, list) or not entries:
            break
        for entry in entries:
            path = entry.get("filename")
            if path:
                changed.append(path)
                scope.append(path)
                if added is not None and entry.get("status") == "added":
                    added.add(path)
            previous = entry.get("previous_filename")
            if previous:
                scope.append(previous)
        if len(entries) < 100:
            break
    if not error and expected is not None and len(changed) != expected:
        # The pages ended before the diff did, so the diff is not known:
        # the scope cannot be judged and the close is refused.
        error = (f"the pull request changes {expected} files and {len(changed)} were read")
    return changed, scope, error


def ticket_key(title):
    """The ticket key from its title, `MO-1077 · name` gives `MO`."""
    match = TICKET_KEY.match(title or "")
    return match.group(1) if match else None


def issue_of(body):
    """The issue number a pull request body refers to."""
    match = ISSUE_REF.search(body or "")
    return int(match.group(1)) if match else None


def fetch_statuses(repo, head):
    return gh_json(["api", f"repos/{repo}/commits/{head}/statuses?per_page=100"])


def _revert_api(repo, endpoint):
    return gh_json(["api", f"repos/{repo}/{endpoint}"])


def _merge_base(repo, base, head):
    if not all(FULL_SHA.fullmatch(ref) for ref in (base, head)):
        raise ValueError("expected full commit SHAs")
    comparison = _revert_api(repo, f"compare/{base}...{head}?per_page=1")
    return comparison["merge_base_commit"]["sha"]


def _tree_delta(before, after):
    return {path: (before.get(path), after.get(path))
            for path in prompt_paths.changed_paths(before, after)}


def _inverse_revert(pr, repo, proof_path=None, checked=None):
    match = REVERT_TITLE.match(pr.get("title") or "")
    if not match:
        return None
    head = pr.get("headRefOid") or ""
    trees = {}

    def tree(ref):
        if not FULL_SHA.fullmatch(ref):
            raise ValueError("expected a full tree ref")
        if ref not in trees:
            listing = _revert_api(repo, f"git/trees/{ref}?recursive=1")
            files = prompt_paths.tree_entries(listing)
            if (files is None or listing["truncated"] is not False
                    or len(files) != sum(row["type"] != "tree" for row in listing["tree"])
                    or any(not kind or not mode or not FULL_SHA.fullmatch(sha)
                           for kind, mode, sha in files.values())):
                raise ValueError("incomplete commit tree")
            trees[ref] = files
        return trees[ref]

    try:
        number = int(match[1])
        original = _revert_api(repo, f"pulls/{number}")
        merged = original.get("merge_commit_sha") or ""
        if original.get("merged") is not True or not FULL_SHA.fullmatch(merged):
            return None
        parent = _revert_api(repo, f"git/commits/{merged}")["parents"][0]["sha"]
        inverse = _tree_delta(tree(merged), tree(parent))
        base = tree(_merge_base(repo, pr["baseRefOid"], head))
        tip = tree(head)
        actual = _tree_delta(base, tip)
        if inverse and actual == inverse:
            return number, inverse, checked == head
        if (checked and checked != head and actual.keys() == inverse.keys()
                and tip.get(proof_path, ())[:2] == ("blob", "100644")
                and _merge_base(repo, checked, head) == checked
                and _tree_delta(tree(checked), tip).keys() == {proof_path}
                and _tree_delta(base, tree(checked)) == inverse):
            return number, inverse, True
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None
    return None


def pure_revert_of(pr, repo=MAC_OPS_REPO):
    """Return the merged PR number if this PR's pinned diff is its exact inverse."""
    inverse = _inverse_revert(pr, repo)
    return inverse[0] if inverse else None


def _revert_receipt(text):
    receipt_lines = {
        "Command: `python3 scripts/mac_ops_fast_check.py`",
        "Working tree clean when the checks ran: yes",
        "Run result: passed",
    }
    checked = CHECKED_COMMIT.search(text or "")
    if not checked:
        return None, None
    table = text.partition("\n| Check | Command | Result | Detail | Seconds |\n")[2].partition("\n\n")[0]
    if receipt_lines <= set(text.splitlines()) and proof_rows(table):
        checks = item_checks(proof_file.FOUND, text)
        if checks["status"] == PASS:
            return checked[1], checks
    return checked[1], None


def _revert_proof(repo, head, path, state, change, status_reader):
    if state == proof_file.MISSING and change and change[1] is None:
        try:
            statuses = (status_reader or fetch_statuses)(repo, head)
            status = latest_status(statuses, MAC_OPS_CHECK_CONTEXT)
            check_state = status.get("state") if status else "missing"
        except (RuntimeError, OSError, ValueError, TypeError, AttributeError):
            check_state = "unreadable"
        return tuple(
            {"item": name, "status": PASS if check_state == "success" else FAIL,
             "required": True, "unknown": check_state != "success",
             "detail": f"{MAC_OPS_CHECK_CONTEXT} is {check_state} on {head}"}
            for name in ("proof file", "checks")
        )
    if state == proof_file.FOUND:
        state = proof_file.MISSING
    return (item_proof(state, path, f"no passing full-check receipt for the revert at {path}"),
            item_checks(state, None))


def _check_provided_files(scope, body, repo, head):
    provided = _provides_tokens(body)
    if not provided:
        return
    permission, _ = scope_texts(body)
    declarations = {
        field.strip().strip("`")
        for line in permission.splitlines()
        for field in re.sub(r"^\s*[-*+]\s+", "", line).split(": ", 1)[0].split(",")
    }
    required = {
        path for path in provided
        if path.startswith("./") or any(token_matches(path, spec) for spec in declarations)
        or ("/" not in path and (token_matches_any(path, declarations)
                                or BARE_EXCLUSION_FILE.fullmatch(path)
                                or DOCKERFILE_TOKEN.fullmatch(path)))
    }
    unscoped_paths = {path for path in provided - required if "/" in path and "." in path.rsplit("/", 1)[1]}
    if not required and not unscoped_paths:
        return

    def fetch(endpoint):
        listing = gh_json(["api", endpoint])
        if not isinstance(listing, dict) or not isinstance(listing.get("truncated"), bool):
            raise ValueError("invalid Git tree response")
        if not listing["truncated"]:
            entries = listing.get("tree")
            if not isinstance(entries, list) or any(
                not isinstance(row, dict) or row.get("type") not in ("blob", "commit", "tree")
                or not isinstance(row.get("path"), str) or not row["path"]
                for row in entries
            ):
                raise ValueError("invalid Git tree entries")
        return listing

    try:
        tree = prompt_paths.tree_paths(fetch, repo, head) if FULL_SHA.fullmatch(head or "") else None
    except (OSError, RuntimeError, ValueError):
        tree = None
    if tree is None:
        if scope["status"] == PASS:
            scope.update(status=FAIL, unknown=True,
                         detail="could not read the PR head tree to check Provides files")
        return
    roots = {path.split("/", 1)[0] for path in tree if "/" in path}
    basenames = {path.rsplit("/", 1)[-1] for path in tree}
    required.update(path for path in unscoped_paths if path.split("/", 1)[0] in roots)
    exact_paths = {path.removeprefix("./") for path in required if "/" in path}
    bare_names = {path for path in required if "/" not in path}
    missing = sorted((exact_paths - tree.keys()) | (bare_names - basenames))
    if missing:
        detail = "missing Provides files at the PR head: " + ", ".join(missing)
        if scope["status"] == FAIL:
            detail = f'{scope["detail"]}. {detail}'
        scope.update(status=FAIL, unknown=False, detail=detail)


def run_check(repo, pr, issue=None, reader=None, status_reader=None):
    """Run the checklist on a merged pull request.

    A reader reads one file at a ref and returns the state and the text
    of it, the way `proof_file.fetch` does. The close step reads through
    GitHub; the replay reads through the local checkout, so it runs
    without the API. A status_reader does the same for the commit
    statuses of a head, and defaults to the API.
    """
    """Run the checklist on a merged pull request."""
    pull = gh_json(["pr", "view", str(pr), "-R", repo, "--json",
                    "state,baseRefOid,headRefOid,body,mergeCommit,title,changedFiles"])
    head = pull["headRefOid"]
    merge = (pull.get("mergeCommit") or {}).get("oid") or head
    added_files = set()
    files, scope_files, files_error = fetch_files(repo, pr, pull.get("changedFiles"), added=added_files)
    number = issue if issue is not None else issue_of(pull.get("body"))
    body = ""
    title = pull.get("title") or ""
    if number is not None:
        ticket = gh_json(["issue", "view", str(number), "-R", repo, "--json", "body,title"])
        ticket_body = ticket.get("body")
        body = ticket_body if isinstance(ticket_body, str) else ""
        title = ticket.get("title") or title
    proof_path = proof_file.path_for(ticket_key(title), number)
    repo_items = None
    state, text, proof_detail = proof_file.MISSING, None, ""
    is_mac_ops = (repo or "").lower() == MAC_OPS_REPO.lower()
    is_srw = (repo or "").lower() == SRW_REPO.lower()
    revert = None
    if is_mac_ops:
        read = reader or (lambda path, ref: proof_file.fetch(repo, path, ref))
        candidate = not files_error and REVERT_TITLE.match(pull.get("title") or "")
        state, text = read(proof_path, head if candidate else merge)
        if candidate:
            checked, receipt_checks = _revert_receipt(text if state == proof_file.FOUND else None)
            revert = _inverse_revert(pull, repo, proof_path, checked)
            if revert and revert[1].keys() != set(scope_files):
                revert = None
            if not revert and head != merge:
                state, text = read(proof_path, merge)
            if revert:
                _, changes, receipt_matches = revert
                if receipt_matches and receipt_checks:
                    repo_items = (item_proof(state, proof_path), receipt_checks)
                else:
                    repo_items = _revert_proof(repo, head, proof_path, state, changes.get(proof_path),
                                               status_reader)
    else:
        statuses = (status_reader or fetch_statuses)(repo, head) if is_srw else []
        repo_items = (item_agent_check(repo, head, pull.get("body"), statuses),
                      item_checks_skipped(repo))
    proof_unknown = False
    if state == proof_file.FOUND and not changed_proof(files, proof_path):
        # The file is on the base branch: it is an earlier run's proof.
        state, text = proof_file.MISSING, None
        proof_detail = (f"the proof file at {proof_path} is not part of this change: the pull "
                        "request does not change it, so it is an earlier run's proof")
        proof_unknown = bool(files_error)
    if not is_mac_ops:
        report, report_detail = "absent", ""
    elif reader is None:
        report, report_detail = report_state(repo, merge)
    else:
        found, _ = reader(COST_REPORT, merge)
        report = {"found": "exists", "missing": "absent"}.get(found, "unknown")
        report_detail = ""
    scope_override = None
    if revert:
        scope_override = {"item": "scope", "status": PASS, "required": True,
                          "detail": f"the diff reverses the merged changes from PR #{revert[0]}"}
    items = checklist(body, pull.get("body") or "", files, state, text, proof_path, report,
                      report_detail, proof_detail, scope_files, files_error, repo_items,
                      strict_scope=is_mac_ops, scope_override=scope_override,
                      pr_title=pull.get("title") or "", added_files=added_files, repo=repo)
    if is_mac_ops and not revert:
        _check_provided_files(items[0], body, repo, head)
    if proof_unknown:
        for item in items:
            if item["item"] in ("proof file", "checks"):
                item["unknown"] = True
    return {"repo": repo, "pr": pr, "issue": number, "merge": merge, "files": files, "items": items}


def main(argv=None):
    parser = argparse.ArgumentParser(description="The close checklist for a merged pull request.")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--issue", type=int)
    args = parser.parse_args(argv)
    try:
        result = run_check(args.repo, args.pr, args.issue)
    except RuntimeError as exc:
        print(f"close check: could not read the pull request: {exc}")
        print("RESULT: FAIL")
        return 1
    print(f"close check: {args.repo}#{args.pr} (merge {result['merge'][:12]})")
    for item in result["items"]:
        print(f"{item['item']}: {item['status']} - {item['detail']}")
    target = f" {args.repo}#{result['issue']}" if result["issue"] is not None else ""
    print(f"RESULT: {'FAIL' if blocking(result['items']) else 'PASS'}{target}")
    return 1 if blocking(result["items"]) else 0


if __name__ == "__main__":
    sys.exit(main())
