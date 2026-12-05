import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# The modules below live next to this file. A caller that loads this file
# by path does not put that directory on the path.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from answer_format import ANSWER_FORMAT
from gate_bar import GATE_BAR
from gate_reply import (JSON_BLOCK as JSON_BLOCK, complete_pass as complete_pass,
                        evidence_lines, minor_only_pass as minor_only_pass, parse_verdict as parse_verdict,
                        read_verdict as read_verdict, verdict as reply_verdict)

LANE_REPOS = ["shyamsivakumar/mac-ops", "shyamsivakumar/strategy-replay-workbench", "shyamsivakumar/fantasy-football-toolkit",
              "shyamsivakumar/catalouge"]
PERSONAL_OWNER = "shyamsivakumar"
ASCEND_PARTS = ("action-underwriting-hub", "ascend-mcp", "data-ops", "/dbt", "/omni")


def merge_repos():
    for candidate in (Path(_BIN_DIR).parent / "config" / "tickets.json", Path.home() / ".coordinator" / "tickets.json"):
        if candidate.exists():
            return list(json.loads(candidate.read_text())["repos"])
    raise FileNotFoundError("tickets.json not found next to the module or in ~/.coordinator")


MERGE_REPOS = merge_repos()

NO_LATER_MERGE = " This thread never merges this pull request later, whoever asks, and reports the request instead."
CHECK_RECORD = re.compile(r"CHECK RECORD: ([0-9a-f]{40}) (\S[^|]*?) \| (passed|failed|not run)")


def check_records_required(repo, settings):
    return repo == "shyamsivakumar/mac-ops" and settings.get("checkCountGuard") != "off"


def check_record_count(report, head, names=None):
    records = set()
    for line in evidence_lines(report):
        if not line.startswith("CHECK RECORD:"):
            continue
        row = CHECK_RECORD.fullmatch(line)
        if not row or row[1] != head or row[3] != "passed" or (names is not None and row[2] not in names):
            return 0
        records.add(row[2])
    return len(records)


def verdict(report, head=None, *, check_names=None):
    outcome = reply_verdict(report)
    if (outcome == "PASS" and head is not None
            and (f"CHECK: PASS {head}" not in evidence_lines(report) or not check_record_count(report, head, check_names))):
        return None
    return outcome


PARTIAL_LINE = re.compile(r"(?im)^[ \t]*(?:[-*>][ \t]+)?\**[ \t]*Partial:\**[ \t]*yes[ \t]*\**[ \t]*\.?[ \t]*$")
PARTIAL_WORD = re.compile(r"(?im)^[ \t]*(?:[-*>][ \t]+)?\**[ \t]*Partial\.\**(?:[ \t]|$)")
PARTIAL_TITLE = re.compile(r"(?i)(?<![\w-])partial(?![\w-])")
LEFT_HEADING = re.compile(r"(?im)^(#{2,3})[ \t]+Left for later[ \t]*:?[ \t]*$")
NEXT_HEADING = re.compile(r"(?m)^#{1,2}[ \t]")
ACCEPTANCE_HEADING = re.compile(r"(?im)^#{2,3}[ \t]+Acceptance\b[^\n]*$")
ACCEPTANCE_ITEM = re.compile(r"(?m)^(?:[-*]|\d+[.)])[ \t]+(\S.*?)[ \t]*$")
ACCEPTANCE_ASK = ("Check every Acceptance item of the ticket on head {head}. Before the final CHECK and VERDICT lines, write one "
                  "line per item as `ACCEPTANCE <n>: met | <evidence on head>` or `ACCEPTANCE <n>: unmet | <what is missing>`. "
                  "A zero-witness proof (0 matched cases, 0 replayed records, 0 tests executed, or an empty sample) counts as unmet. "
                  "An unmet item is a Major finding with `VERDICT: FAIL` unless the pull request is a declared partial that "
                  "names the item under `## Left for later`.")
PARTIAL_MARKER_ASK = (" When the title or body calls the work partial, or `## Left for later` names ticket scope this diff "
                      "does not deliver, and the body lacks the exact line `Partial: yes`, report a Major finding that tells "
                      "the builder to add the line `Partial: yes`. If a partial PR body contains any GitHub auto-closing "
                      "keyword (`Closes #N`, `Fixes #N`, `Resolves #N`), report a Major finding (`VERDICT: FAIL`) telling "
                      "the builder to replace it with `Refs #N`.")
CLOSING_WORD = re.compile(r"(?i)\b(?:closes?|closed|fix(?:es|ed)?|resolves?|resolved)\b")
CLOSING_URL = re.compile(r"^[ \t]*:?[ \t]*https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/(\d+)\b", re.IGNORECASE)
SIZE_EXCLUDED_PREFIXES = ("evidence/", "docs/", "evals/harbor/tasks/")
RECUT_LINES = 300
PARTIAL_MIN_LINES = 200
PARTIAL_ASK = ("This pull request is partial: its body has `Partial: yes` and lists the rest under `## Left for later`. "
               "Work listed there is no finding; anything missing that the list does not name is. "
               "The delivered part must be complete, safe and proven on its own. Nothing closes the issue. "
               "If the PR body uses any GitHub auto-closing keyword (`Closes #N`, `Fixes #N`, `Resolves #N`), "
               "report a Major finding (`VERDICT: FAIL`) telling the builder to replace it with `Refs #N`.")
PARTIAL_PROVIDES = ("Verify only the Provides claims the delivered part makes on head {head}; a claim the left work "
                    "delivers is not checked. Include the exact line `PROVIDES: PASS {head}` before the final CHECK and "
                    "VERDICT lines whenever every claim of the delivered part holds, and `PROVIDES: FAIL {head}` with "
                    "`VERDICT: FAIL` when one does not. A PASS reply without the PROVIDES line is read as no verdict.")


def acceptance_items(body):
    text = (body or "").replace("\r\n", "\n")
    heading = ACCEPTANCE_HEADING.search(text)
    if not heading:
        return []
    return ACCEPTANCE_ITEM.findall(NEXT_HEADING.split(text[heading.end():], 1)[0])


def partial_claim(body, title=""):
    from pr_refs import FENCED_BLOCK
    text = FENCED_BLOCK.sub(" ", (body or "").replace("\r\n", "\n"))
    if not (PARTIAL_LINE.search(text) or PARTIAL_WORD.search(text) or PARTIAL_TITLE.search(title or "")):
        return None
    heading = LEFT_HEADING.search(text)
    if not heading:
        return ""
    next_heading = re.compile(rf"(?m)^#{{1,{len(heading.group(1))}}}[ \t]")
    return next_heading.split(text[heading.end():], 1)[0].strip()


_EMPTY_LEFT = re.compile(r"(?i)^(?:[-*•]\s*)?(?:\(?none\)?|nothing|n/?a|no remaining(?: work)?|empty)\.?\s*$")
_TILDE_BLOCK = re.compile(r"(?ms)^~{3,}.*?(?:^~{3,}\s*$|\Z)")
_UNCLOSED_TICK = re.compile(r"(?ms)^`{3,}.*\Z")
_HTML_COMMENT = re.compile(r"(?s)<!--.*?-->")


def _left_for_later_section(text):
    for heading in LEFT_HEADING.finditer(text):
        next_heading = re.compile(rf"(?m)^#{{1,{len(heading.group(1))}}}[ \t]")
        section = next_heading.split(text[heading.end():], 1)[0].strip()
        lines = [line.strip() for line in section.splitlines() if line.strip()]
        if lines and not all(_EMPTY_LEFT.match(line) for line in lines):
            return section
    return ""


def closing_issue_refs(body):
    """GitHub auto-closing issue references (`Closes #N`, `Fixes #N`, `Resolves #N`) outside code spans."""
    from pr_refs import FENCED_BLOCK, PR_REF_NUMBER, reference_numbers
    text = FENCED_BLOCK.sub(" ", (body or "").replace("\r\n", "\n"))
    text = _HTML_COMMENT.sub(" ", _UNCLOSED_TICK.sub(" ", _TILDE_BLOCK.sub(" ", text)))
    text = re.sub(r"`[^`\n]*`", " ", text)
    found = []
    for line in text.splitlines():
        qualified = [token.span() for token in PR_REF_NUMBER.finditer(line)]
        for match in CLOSING_WORD.finditer(line):
            if any(start <= match.start() < end for start, end in qualified):
                continue
            if match.start() and line[match.start() - 1] in "'\"`":
                continue
            verb = match.group(0)
            url = CLOSING_URL.match(line[match.end():])
            if url:
                found.append(f"{verb} {url.group(1)}#{url.group(2)}")
                continue
            for named_repo, number in reference_numbers(line, match.end()):
                ref = f"{named_repo}#{number}" if named_repo else f"#{number}"
                found.append(f"{verb} {ref}")
    return found


def partial_closing_refs(body, title=""):
    """Auto-closing issue references on a partial PR (empty when not partial or none present)."""
    from pr_refs import FENCED_BLOCK
    text = _TILDE_BLOCK.sub(" ", FENCED_BLOCK.sub(" ", (body or "").replace("\r\n", "\n")))
    if partial_claim(body, title) is None and not _left_for_later_section(text):
        return []
    return closing_issue_refs(body)


def is_test_file(f):
    name = f["filename"]
    base = name.rsplit("/", 1)[-1]
    return (base.startswith("test_") or base.endswith("_test.py")
            or "selftest" in name or "tests" in name.split("/"))


def counted_code_file(f):
    name = f["filename"]
    base = name.rsplit("/", 1)[-1]
    if name.startswith(SIZE_EXCLUDED_PREFIXES) or name.endswith(".md"):
        return False
    if "fixtures" in name.split("/") or "proof" in base:
        return False
    if f.get("status") != "added" and is_test_file(f):
        return False
    return True


def _patch_lines(f, sign):
    return [line[1:].strip() for line in (f.get("patch") or "").splitlines()
            if line.startswith(sign) and not line.startswith(sign * 3) and line[1:].strip()]


def moved_lines(files):
    """Added non-blank lines whose text is also among the PR's deleted lines: a move, not new code."""
    deleted = {}
    for f in files:
        for text in _patch_lines(f, "-"):
            deleted[text] = deleted.get(text, 0) + 1
    moved = 0
    for f in files:
        for text in _patch_lines(f, "+"):
            if deleted.get(text):
                deleted[text] -= 1
                moved += 1
    return moved


def code_size(files):
    """Counted code lines are new lines only (Shyam, 2026-12-02): added non-blank lines minus lines the PR only
    moves. Deleted lines are not charged. A file without a patch counts all its additions."""
    code = [f for f in files if counted_code_file(f)]
    added = sum(len(_patch_lines(f, "+")) if f.get("patch") is not None else f["additions"] for f in code)
    return added - moved_lines([f for f in code if f.get("patch") is not None]), len(code)


def size_numbers(files):
    proof = [f for f in files if not counted_code_file(f) and not f["filename"].startswith("docs/")
             and (f["filename"].startswith("evidence/") or not f["filename"].endswith(".md"))]
    runtime, count = code_size(files)
    return {"runtime": runtime, "proof": sum(f["additions"] + f["deletions"] for f in proof), "files": count}


DELETION_ONLY_UNWIRE_MAX = 150


def deletion_only_summary(files, max_unwire=DELETION_ONLY_UNWIRE_MAX):
    """Summary dict when a diff meets preliminary deletion-only counts, else None."""
    non_ev = [f for f in files if not f["filename"].startswith("evidence/")]
    removed = [f for f in non_ev if f.get("status") == "removed"]
    if not non_ev or not any(counted_code_file(f) for f in removed):
        return None
    if any(f.get("status") not in ("removed", "modified") or f.get("binary") for f in non_ev):
        return None
    kept = [f for f in non_ev if f.get("status") == "modified"]
    kept_lines = sum(f["additions"] + f["deletions"] for f in kept)
    if kept_lines > max_unwire:
        return None
    return {"deleted_files": len(removed), "deleted_lines": sum(f["deletions"] for f in removed),
            "kept_files": len(kept), "kept_lines": kept_lines}


def is_deletion_only(files, max_unwire=DELETION_ONLY_UNWIRE_MAX):
    return deletion_only_summary(files, max_unwire) is not None


STRICT_SIZE_REPOS = frozenset({"shyamsivakumar/mac-ops"})


def _is_size_meta(path):
    return path.startswith(SIZE_EXCLUDED_PREFIXES) or path.endswith(".md")


def is_new_web_only(files):
    """True when a diff only adds new files under web/ (plus docs/evidence/proofs) without changing existing behavior."""
    for f in files:
        prev = f.get("previous_filename") or ""
        if prev and not _is_size_meta(prev):
            return False
        if f.get("status") == "renamed" and (not prev or not _is_size_meta(prev)):
            return False
    non_meta = [f for f in files if not _is_size_meta(f["filename"])]
    code = [f for f in non_meta if counted_code_file(f)]
    if not code or any(f.get("status") != "added" for f in non_meta):
        return False
    return all("web" in f["filename"].split("/")[:-1] for f in code)


def size_text(files, cap_lines, cap_files, *, guidance=False):
    n = size_numbers(files)
    label = (f"guidance {cap_lines} lines, {cap_files} files — a builder may exceed this when splitting would only create "
             "a dependent chain of PRs; judge on findings, not size alone" if guidance else f"caps {cap_lines} lines, {cap_files} files")
    text = (f"Computed counts, from the same function as `ticket size`; do not recount: runtime {n['runtime']} code lines in "
            f"{n['files']} code files ({label}); proof, fixture and evidence lines {n['proof']}. "
            "The cap counts runtime code only.")
    if guidance and is_new_web_only(files):
        text += " New files under web/ (no existing behavior changed): never re-cut for size."
    summary = deletion_only_summary(files, cap_lines)
    if summary is not None:
        text += (f" Deletion-only exception (preliminary count match: {summary['deleted_files']} deleted files, {summary['deleted_lines']} deleted lines; "
                 f"{summary['kept_lines']} changed lines in {summary['kept_files']} kept files <= {cap_lines} unwiring cap): "
                 f"grant exemption from the {cap_lines}-line and {cap_files}-file caps only after confirming kept-file edits are unwiring only, "
                 "no kept callers remain, deleted tests/fixtures/proofs only cover deleted modules (tests covering kept code may not be deleted), "
                 "and required (a)/(b)/(c) proofs pass.")
    return text


def edited_proof_or_test(files, max_unwire=DELETION_ONLY_UNWIRE_MAX):
    allow_removed = is_deletion_only(files, max_unwire)
    return [f["filename"] for f in files
            if f.get("status") != "added"
            and not (allow_removed and f.get("status") == "removed")
            and (is_test_file(f) or "proof" in f["filename"].rsplit("/", 1)[-1]
                 or f["filename"].startswith("evidence/"))]


def diff_files(base="origin/main", cwd=None, timeout=30):
    def git_b(*args):
        return subprocess.run(["git", *args], capture_output=True, check=True, cwd=cwd, timeout=timeout).stdout
    rev = f"{git_b('rev-parse', '--verify', base).decode('ascii').strip()}...{git_b('rev-parse', '--verify', 'HEAD').decode('ascii').strip()}"
    ns = [x for x in git_b("diff", "--name-status", "-z", rev).split(b"\0") if x]
    statuses, i = {}, 0
    while i < len(ns):
        code = ns[i].decode("ascii", "replace")
        if code.startswith(("R", "C")):
            if i + 2 >= len(ns):
                raise ValueError(f"truncated rename status: {code}")
            statuses[os.fsdecode(ns[i + 2])] = "added" if code.startswith("C") else "renamed"
            i += 3
        else:
            if i + 1 >= len(ns):
                raise ValueError(f"truncated status: {code}")
            statuses[os.fsdecode(ns[i + 1])] = {"A": "added", "D": "removed", "M": "modified", "T": "modified"}.get(code, "unknown")
            i += 2
    raw = [x for x in git_b("diff", "--numstat", "-z", rev).split(b"\0")]
    if raw and raw[-1] == b"":
        raw.pop()
    files, seen, j = [], set(), 0
    while j < len(raw):
        plus_b, minus_b, name_b = raw[j].split(b"\t", 2)
        if name_b == b"":
            if j + 2 >= len(raw):
                raise ValueError(f"truncated rename numstat: {raw[j]!r}")
            name, j = os.fsdecode(raw[j + 2]), j + 3
        else:
            name, j = os.fsdecode(name_b), j + 1
        plus, minus = plus_b.decode("ascii"), minus_b.decode("ascii")
        binary = plus == "-" or minus == "-"
        if name not in statuses:
            raise ValueError(f"git diff status/numstat mismatch for {name!r}")
        seen.add(name)
        entry = {"filename": name, "status": statuses[name], "additions": 0 if binary else int(plus), "deletions": 0 if binary else int(minus)}
        if binary:
            entry["binary"] = True
        files.append(entry)
    if set(statuses) != seen:
        raise ValueError(f"git diff status/numstat mismatch: missing {sorted(set(statuses) - seen)[0]!r}")
    return files


def partial_state(body, read_files, title=""):
    claim = partial_claim(body, title)
    if claim is None:
        return None
    return bool(claim) and PARTIAL_MIN_LINES <= code_size(read_files())[0] <= RECUT_LINES


def thread_is_gone(report):
    """True when a thread read says the thread no longer exists."""
    text = report if isinstance(report, str) else json.dumps(report)
    return "thread_not_found" in text or "thread not found" in text


def pass_lines(reply, head=None):
    """The PROVIDES, CHECK and VERDICT lines of a gate reply, for a durable record."""
    plain = [line if line.startswith("CHECK RECORD:") else re.sub(r"[*`_]", "", line)
             for line in evidence_lines(reply)]
    lines = [line for line in plain if re.match(r"(?:PROVIDES|CHECK|CHECK RECORD|VERDICT):", line)]
    if head and minor_only_pass(reply, head, provides=False):
        lines = ["VERDICT: PASS" if line.startswith("VERDICT:") else line for line in lines]
    return "\n".join(lines)


def recorded_pass(repo, number, head, base=None):
    """The gate reply a journal record holds for this exact head, or None."""
    import journal
    for path in sorted(Path(journal.journal_dir()).glob("events-*.jsonl"), reverse=True):
        try:
            rows = path.read_text(errors="replace").splitlines()
        except OSError:
            return None
        for line in reversed(rows):
            if head not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (not isinstance(row, dict) or row.get("event") != "gate_verdict"
                    or row.get("repo") != repo or row.get("pr") != number or row.get("head") != head):
                continue
            data = row.get("data") if isinstance(row.get("data"), dict) else {}
            if data.get("verdict") != "PASS" or (base and data.get("base") and data["base"] != base):
                return None
            lines = data.get("lines") if isinstance(data.get("lines"), str) else ""
            if not complete_pass(lines, head):
                return None
            return {"reply": lines, "thread": row.get("thread") or ""}
    return None


JSON_VERDICT_ASK = """Machine-readable verdict. Before the final CHECK and VERDICT lines, post exactly one fenced json block, and only one:

```json
{"verdict": "PASS", "findings": [{"id": "F1", "severity": "major", "bar_clause": "the bar line this finding breaks", "path": "file/that/changed.py", "line": 42, "text": "what is wrong, in one sentence", "fixed_when": "the check that proves it is fixed"}]}
```

- "verdict" is "PASS" or "FAIL" and must match the VERDICT line.
- "findings" holds one entry per finding, in the order you list them in prose. Use an empty list when there are none.
- Every entry carries all seven keys: id, severity, bar_clause, path, line, text, fixed_when. Use "n/a" for path and null for line when a finding has no file.
- Follow the block with a one-line prose summary of the verdict.
- The VERDICT line stays last, after the json block and the summary."""


def report_for_builder(report):
    data = parse_verdict(report)
    if data is None:
        return report
    lines = [f"[{f.get('severity', '')}] {f.get('path', '')}:{f.get('line', '')} {f.get('text', '')} (fixed when: {f.get('fixed_when', '')})"
             for f in data["findings"]]
    return report + "\n\nFindings from the verdict block:\n" + "\n".join(lines)


PROMPT_SCOPE = " This pull request's task is prompt, skill or playbook text."


def brief_base(message, head):
    found = re.search(rf"git diff origin/(\S+?)\.\.\.{re.escape(head)}", message)
    return found.group(1) if found else None


SHYAM_REVIEW_LABEL = "merge:shyam-review"
SHYAM_REVIEW_HOLD = "shyam review hold"


def has_shyam_review_label(labels):
    return any((label.get("name") if isinstance(label, dict) else label) == SHYAM_REVIEW_LABEL for label in (labels or []))


def merge_mode(repo, settings, ascend=None, manual=False):
    if ascend is None:
        ascend = (settings.get("ascend", False) or repo.split("/")[0] != PERSONAL_OWNER
                  or any(part in repo for part in ASCEND_PARTS))
    if settings.get("merge") == "manual" or manual:
        return "manual"
    if ascend:
        return "ascend"
    return "lane" if repo in MERGE_REPOS else "reviewer"


def brief_merger(message):
    if any(" trusted operator command is `gh pr merge " in line for line in evidence_lines(message)):
        return "reviewer-merges"
    if any(message.startswith(gate_brief_prefix(json_verdict=variant) + "\n\nMerge owner: trusted launcher\n")
           for variant in (False, True)):
        return "launcher-merges"
    return "reviewer-merges" if re.search(r"(?m)^If and only if CHECK and VERDICT are PASS on .+, run `gh pr merge ", message) else "lane-merges"


def manual_gate_ending():
    return "Do not merge or close; Shyam merges passed PRs himself." + NO_LATER_MERGE


GATE_REVIEW_RULES = """Type: review gate · finish in 4 minutes.
Check out nothing. Do NOT rerun the suite.
Re-read prior gate findings and say whether each is resolved.
Tag findings critical, major, minor with file:line. Runtime changes outside the task, unrelated test weakening, circular proof and workflow files are major; secrets are critical.
List any test, selftest or fixture lines the PR deletes; a PR that removes test or selftest lines to satisfy a scope or size rule is a major finding. Exception (deletion-only PRs): a PR whose diff only deletes files plus at most 150 changed lines in kept files for import, route, link and config unwiring is exempt from the 150-line and 3-file caps and may delete tests, fixtures and proofs that ONLY exercise deleted modules when it shows (a) a git grep / import walk with no kept caller of any deleted path, (b) `timeout 900 bash scripts/check.sh` / repo check CHECK: PASS on head (with pinned dashboard case where applicable), and (c) Bot 1 and parity proofs still pass where applicable; deleting any test that covers kept code is still a major finding."""


MAC_OPS_SIZE_BAR = ("The strict cap for `mac-ops` is 300 counted lines and 3 code files (Shyam, 2026-12-02). "
                    "Count new lines only. Lines moved between files are free.")


def gate_writes_tests(repo, settings):
    return repo == "shyamsivakumar/mac-ops" and settings.get("gateWritesTests") == "on"


def gate_brief_prefix(json_verdict=False):
    parts = [GATE_REVIEW_RULES, GATE_BAR, MAC_OPS_SIZE_BAR, ANSWER_FORMAT, "Never call emp. Never print secrets."]
    if json_verdict:
        parts.append(JSON_VERDICT_ASK)
    return "\n".join(parts)


def gate_brief_prefix_sha(json_verdict=False):
    return hashlib.sha256(gate_brief_prefix(json_verdict=json_verdict).encode()).hexdigest()


def build_gate_brief(settings, repo, issue, number, head, publisher, base="main", fast_forward_main=True, ascend_override=None, proof=None, proof_path=None, proof_state=None, prompt=False, json_verdict=False, partial=None, sizes=None, manual=False, acceptance=None):
    import proof_file
    mode = merge_mode(repo, settings, ascend_override, manual=manual)
    merge = ("Ascend repo: do not merge; stop at the verdict." if mode == "ascend" else
             "Do not merge, close or fast-forward main. The launcher owns the merge." + NO_LATER_MERGE
             + " The following landing checklist belongs to the launcher and trusted operators only. "
             f"After CHECK, PROVIDES and VERDICT pass and GitHub checks are green, the launcher pins the squash merge "
             f"to {head} with the same head check as `--match-head-commit {head}`. The launcher must report the merge commit or refusal.")
    provides_ask = (f"Verify every Provides claim from the ticket on head {head}. A ticket with no Provides section has "
                    f"no claims, so it passes this check trivially. Include the exact line `PROVIDES: PASS {head}` before "
                    f"the final CHECK and VERDICT lines whenever every claim holds, and `PROVIDES: FAIL {head}` with "
                    f"`VERDICT: FAIL` when one does not. A PASS reply without the PROVIDES line is read as no verdict.")
    lane = mode == "lane"
    if lane:
        merge = ("Do not merge or fast-forward main: the lane does both on your verdict. Nothing closes the issue." if partial is not None else
                 "Do not merge, close the issue or fast-forward main: the lane does all three on your verdict.") + NO_LATER_MERGE
    fast_forward = ("" if mode == "ascend" or lane or not fast_forward_main else
                    " Only when that merge produced a merge commit, fast-forward this repository's local main to origin/main and never force: "
                    "find the worktree that has main checked out in `git worktree list` and run `git fetch origin` then "
                    "`git merge --ff-only origin/main` there; when no worktree has main checked out, run `git fetch origin main:main`. "
                    "Report `git rev-parse main origin/main` (one hash twice) or the exact refusal. Fast-forward no other repository.")
    close = ("" if lane else
             " Ascend repo: do not close the issue." if mode == "ascend" else
             f" Only when that merge produced a merge commit, verify every Provides claim from the ticket on that merge commit and report the commit SHA, evidence and result for each claim. If any Provides claim is false, missing or unverified, close nothing and report the refusal. "
             f"Before the close, run the close checklist: `python3 coordinator/bin/close_check.py --repo {repo} --pr {number}"
             + (f" --issue {issue}" if issue is not None else "") + "` (the coordinator's mac-ops checkout holds it). "
             "If it ends `RESULT: FAIL`, send the work back to the builder with the failing item it names, close nothing, and report the refusal. "
             f"Only after every Provides claim passes on the merge commit and the checklist passes, close the ticket: run `gh issue close {issue} -R {repo} --comment \"VERDICT: PASS. Merged via #{number} (<merge commit sha>).\"` with <merge commit sha> the merge commit you reported, or read it with `gh pr view {number} -R {repo} --json mergeCommit --jq .mergeCommit.oid` when the merge output did not give it. On VERDICT: FAIL, or when the merge did not happen, close nothing.")
    if partial is not None and close and mode != "ascend":
        close = " Close nothing: this pull request is partial, so the issue stays open."
    if issue is None:
        close = " No ticket is associated with this PR; close no issue."
    if partial:
        provides_ask = PARTIAL_ASK + " " + PARTIAL_PROVIDES.format(head=head)
    check = (f"Confirm srw/agent-check success on {head} using gh api repos/{repo}/commits/{head}/statuses."
             if publisher else f"Confirm the exact PR-body line `Builder check: PASS {head}`.")
    task = f"https://github.com/{repo}/issues/{issue}" if issue is not None else f"https://github.com/{repo}/pull/{number}"
    label = f"{settings['key']}-{issue}" if issue is not None else f"{settings['key']} PR"
    source = "ticket" if issue is not None else "PR description"
    receipt_state = proof_state or (proof_file.FOUND if proof else proof_file.MISSING)
    proof_text = proof_file.section(receipt_state, proof, proof_path)
    if check_records_required(repo, settings):
        proof_text = proof_text.replace("only adds the proof file", "only adds or refreshes the proof file")
        if receipt_state == proof_file.MISSING:
            proof_text = f"Proof file: this pull request carries none at `{proof_path}`. The gate must retry."
        check += (
            f"\nBefore reviewing the diff or giving a verdict, read the proof file's check rows and run "
            f"`gh pr view {number} -R {repo} --json headRefOid,statusCheckRollup`. Confirm both are for {head}. "
            "Confirm the receipt records a clean passing run. Use `git merge-base --is-ancestor` and "
            "`git diff --name-only <checked commit> <PR head>` to verify its scope. "
            "If the receipt names an ancestor, the only changed file may be the receipt itself. "
            "An empty rollup is unverified. If either source cannot be read or lists zero checks, report the gap "
            "and leave out the CHECK, PROVIDES and VERDICT lines and the JSON verdict so the gate can retry. "
            "The retry instruction overrides the reply format below. "
            "Object only to objective gaps such as later file changes, a required output without evidence, "
            "or a failed, skipped or pending check. When all checks pass, keep the check findings list empty. "
            f"Before CHECK: PASS, cite a passed receipt row on its own line as `CHECK RECORD: {head} <check name> | passed`. "
            "Use the receipt's exact check name. A PASS without that record is discarded."
        )
    if sizes:
        proof_text += "\n" + sizes
    writes_tests = gate_writes_tests(repo, settings)
    prefix = gate_brief_prefix(json_verdict=json_verdict or writes_tests)
    if writes_tests:
        prefix += (
            "\n\nAdd a `Failing test:` line to every Major finding with the path and exact command. "
            "Use one new `tests/test_*.py` module with an assertion that fails on the reviewed head. "
            "Use `python3 -m unittest tests.test_name` with the module name matching the file. "
            "Keep the test self-contained and use fixtures or mocks for subprocesses, host files and network calls. "
            "In the JSON finding, set `failing_test` to an object with `path`, `content` and `command` strings. "
            "Put the file content only in that JSON field. "
            "When you cannot write one, say `Failing test: none (<why>)` and use `none (<why>)` as the JSON field. "
            "The harness runs the test. Keep the severity even when there is no test."
        )
    acceptance_ask = ""
    if issue is not None:
        listed = ("The ticket's Acceptance items:\n" + "\n".join(f"{n}. {item}" for n, item in enumerate(acceptance, 1))
                  if acceptance else "Number the items in the order the ticket lists them.")
        marker_ask = PARTIAL_MARKER_ASK if partial is False else ""
        acceptance_ask = "\n" + ACCEPTANCE_ASK.format(head=head) + marker_ask + " " + listed
    tail = f"""{label} review and merge{PROMPT_SCOPE if prompt else ''} · #{number} {head}
Task: {task}
Read the {source} and diff only: `git fetch origin && git diff origin/{base}...{head}`.
{check}
{proof_text}
Reconfirm the PR head is {head}; otherwise CHECK: FAIL. End `CHECK: PASS {head}` or `CHECK: FAIL {head}`, then exactly `VERDICT: PASS` or `VERDICT: FAIL`, as plain text with no markdown and no sentence after them.
{manual_gate_ending() if mode == "manual" else merge + fast_forward + close} {provides_ask}{acceptance_ask}"""
    return prefix + "\n\n" + ("Merge owner: trusted launcher\n" if mode == "reviewer" else "") + tail
