import json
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

# The sentence a prompt pull request ends on: it never merges itself.
PROMPT_NO_MERGE = (
    "This pull request changes prompt, skill or playbook files, and a change like that never "
    "auto-merges (Shyam): do not merge. Stop at the verdict and report it; Shyam merges a passing one himself."
)

NO_LATER_MERGE = " This thread never merges this pull request later, whoever asks, and reports the request instead."


def verdict(report):
    lines = [line for line in report.splitlines() if line.strip()]
    match = lines and re.match(r"VERDICT:\s*(PASS|FAIL)\b", re.sub(r"[*`_]", "", lines[-1]))
    return match.group(1) if match else None


PARTIAL_LINE = re.compile(r"(?im)^[ \t]*(?:[-*>][ \t]+)?\**[ \t]*Partial:\**[ \t]*yes[ \t]*\**[ \t]*\.?[ \t]*$")
LEFT_HEADING = re.compile(r"(?im)^#{2,3}[ \t]+Left for later[ \t]*:?[ \t]*$")
NEXT_HEADING = re.compile(r"(?m)^#{1,2}[ \t]")
SIZE_EXCLUDED_PREFIXES = ("evidence/", "docs/", "evals/harbor/tasks/")
RECUT_LINES = 300
PARTIAL_MIN_LINES = 200
PARTIAL_ASK = ("This pull request is partial: its body has `Partial: yes` and lists the rest under `## Left for later`. "
               "Work listed there is no finding; anything missing that the list does not name is. "
               "The delivered part must be complete, safe and proven on its own. Nothing closes the issue.")
PARTIAL_PROVIDES = ("Verify only the Provides claims the delivered part makes on head {head}; a claim the left work "
                    "delivers is not checked. Include the exact line `PROVIDES: PASS {head}` before the final CHECK and "
                    "VERDICT lines whenever every claim of the delivered part holds, and `PROVIDES: FAIL {head}` with "
                    "`VERDICT: FAIL` when one does not. A PASS reply without the PROVIDES line is read as no verdict.")


def partial_claim(body):
    from pr_refs import FENCED_BLOCK
    text = FENCED_BLOCK.sub(" ", (body or "").replace("\r\n", "\n"))
    if not PARTIAL_LINE.search(text):
        return None
    heading = LEFT_HEADING.search(text)
    return NEXT_HEADING.split(text[heading.end():], 1)[0].strip() if heading else ""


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


def code_size(files):
    code = [f for f in files if counted_code_file(f)]
    return sum(f["additions"] + f["deletions"] for f in code), len(code)


def size_numbers(files):
    proof = [f for f in files if not counted_code_file(f) and not f["filename"].startswith("docs/")
             and (f["filename"].startswith("evidence/") or not f["filename"].endswith(".md"))]
    runtime, count = code_size(files)
    return {"runtime": runtime, "proof": sum(f["additions"] + f["deletions"] for f in proof), "files": count}


def size_text(files, cap_lines, cap_files):
    n = size_numbers(files)
    return (f"Computed counts, from the same function as `ticket size`; do not recount: runtime {n['runtime']} code lines in "
            f"{n['files']} code files (caps {cap_lines} lines, {cap_files} files); proof, fixture and evidence lines {n['proof']}. "
            "The cap counts runtime code only.")


def edited_proof_or_test(files):
    return [f["filename"] for f in files
            if f.get("status") != "added"
            and (is_test_file(f) or "proof" in f["filename"].rsplit("/", 1)[-1]
                 or f["filename"].startswith("evidence/"))]


def diff_files(base="origin/main", cwd=None):
    def git(*args):
        return subprocess.run(["git", *args, f"{base}...HEAD"], capture_output=True, text=True, check=True, cwd=cwd).stdout
    ns = [x for x in git("diff", "--name-status", "-z").split("\0") if x]
    added, i = {}, 0
    while i < len(ns):
        code = ns[i]
        if code.startswith(("R", "C")):
            if i + 2 >= len(ns):
                raise ValueError(f"truncated rename status: {code}")
            added[ns[i + 2]] = False
            i += 3
        else:
            if i + 1 >= len(ns):
                raise ValueError(f"truncated status: {code}")
            added[ns[i + 1]] = code == "A"
            i += 2
    raw = git("diff", "--numstat", "-z").split("\0")
    if raw and raw[-1] == "":
        raw.pop()
    files, j = [], 0
    while j < len(raw):
        plus, minus, name = raw[j].split("\t", 2)
        if name == "":
            if j + 2 >= len(raw):
                raise ValueError(f"truncated rename numstat: {raw[j]}")
            name = raw[j + 2]
            j += 3
        else:
            j += 1
        files.append({"filename": name, "status": "added" if added.get(name, False) else "modified",
                      "additions": int(plus) if plus != "-" else 0, "deletions": int(minus) if minus != "-" else 0})
    return files


def partial_state(body, read_files):
    claim = partial_claim(body)
    if claim is None:
        return None
    return bool(claim) and PARTIAL_MIN_LINES <= code_size(read_files())[0] <= RECUT_LINES


def complete_pass(reply, head, provides=True):
    """True when a gate reply carries every line `ticket close` requires on this head."""
    lines = [line.rstrip() for line in reply.splitlines()]
    return (bool(lines) and verdict(reply) == "PASS" and f"CHECK: PASS {head}" in lines
            and (not provides or f"PROVIDES: PASS {head}" in lines))


RECORDED_EVENTS = ("merged", "merged_outside_lane")


EMPHASIS = re.compile(r"[*`_]")


def pass_lines(reply):
    """The PROVIDES, CHECK and VERDICT lines of a gate reply, for a durable record.

    `verdict` reads a verdict through markdown emphasis, so a bold verdict
    line is a PASS the live check accepts. The record drops the same
    characters, so the lines it holds are accepted exactly as the thread's
    reply was.
    """
    kept = []
    for line in (reply or "").splitlines():
        plain = EMPHASIS.sub("", line.rstrip())
        if re.match(r"(?:PROVIDES|CHECK|VERDICT):", plain):
            kept.append(plain)
    return "\n".join(kept)


def recorded_pass(repo, number, head, base=None):
    """The gate reply a durable journal record holds for this exact head, or None.

    A gate thread can be gone before the merge lands, so the lane writes the
    lines it read to the journal. A row written before that carries only the
    verdict, and counts when the same head also merged: the lane merges on
    nothing but its own complete PASS.
    """
    import journal
    found = {}
    for path in sorted(Path(journal.journal_dir()).glob("events-*.jsonl"), reverse=True):
        try:
            rows = path.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(rows):
            if head not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (not isinstance(row, dict) or row.get("repo") != repo or row.get("pr") != number
                    or row.get("head") != head):
                continue
            data = row.get("data") if isinstance(row.get("data"), dict) else {}
            if row.get("event") == "gate_verdict":
                found.setdefault("verdict", (row, data))
            elif row.get("event") in RECORDED_EVENTS:
                found.setdefault("merged", (row, data))
        if len(found) == 2:
            break
    row, data = found.get("verdict", (None, {}))
    if row is None or data.get("verdict") != "PASS" or (base and data.get("base") and data["base"] != base):
        return None
    lines = data.get("lines") if isinstance(data.get("lines"), str) else ""
    legacy = not lines and "merged" in found
    if not legacy and not (complete_pass(lines, head) or complete_pass(lines, head, provides=False)):
        return None
    return {"reply": lines, "thread": row.get("thread") or "", "legacy": legacy}


JSON_VERDICT_ASK = """Machine-readable verdict. Before the final CHECK and VERDICT lines, post exactly one fenced json block, and only one:

```json
{"verdict": "PASS", "findings": [{"id": "F1", "severity": "major", "bar_clause": "the bar line this finding breaks", "path": "file/that/changed.py", "line": 42, "text": "what is wrong, in one sentence", "fixed_when": "the check that proves it is fixed"}]}
```

- "verdict" is "PASS" or "FAIL" and must match the VERDICT line.
- "findings" holds one entry per finding, in the order you list them in prose. Use an empty list when there are none.
- Every entry carries all seven keys: id, severity, bar_clause, path, line, text, fixed_when. Use "n/a" for path and null for line when a finding has no file.
- Follow the block with a one-line prose summary of the verdict.
- The VERDICT line stays last, after the json block and the summary."""


JSON_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)


def valid_finding(entry):
    return (isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in ("severity", "path", "text"))
            and "line" in entry
            and (entry["line"] is None or (isinstance(entry["line"], int) and not isinstance(entry["line"], bool))))


def parse_verdict(report):
    for block in reversed(JSON_BLOCK.findall(report)):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("verdict") in ("PASS", "FAIL") and isinstance(data.get("findings"), list) \
                and all(valid_finding(f) for f in data["findings"]):
            return data
    return None


def read_verdict(report):
    data = parse_verdict(report)
    outcome = verdict(report)
    if data:
        return (data["verdict"] if outcome in (None, data["verdict"]) else "CONFLICT", data["findings"])
    findings = [{"severity": s, "path": p, "line": int(l), "text": t.strip()}
                for s, p, l, t in re.findall(r"\[(critical|major|minor)\]\s+(\S+?):(\d+)(.*)", report)]
    return (outcome, findings)


def report_for_builder(report):
    data = parse_verdict(report)
    if data is None:
        return report
    lines = [f"[{f.get('severity', '')}] {f.get('path', '')}:{f.get('line', '')} {f.get('text', '')} (fixed when: {f.get('fixed_when', '')})"
             for f in data["findings"]]
    return report + "\n\nFindings from the verdict block:\n" + "\n".join(lines)


PROMPT_CLOSE_NOTHING = " Do not close the issue either: the merge that would close it is Shyam's."


def brief_base(message, head):
    found = re.search(rf"git diff origin/(\S+?)\.\.\.{re.escape(head)}", message)
    return found.group(1) if found else None


def merge_mode(repo, settings, ascend=None):
    if ascend is None:
        ascend = (settings.get("ascend", False) or repo.split("/")[0] != PERSONAL_OWNER
                  or any(part in repo for part in ASCEND_PARTS))
    if settings.get("merge") == "manual":
        return "manual"
    if ascend:
        return "ascend"
    return "lane" if repo in MERGE_REPOS else "reviewer"


def brief_merger(message):
    return "reviewer-merges" if "gh pr merge" in message else "lane-merges"


def manual_gate_ending():
    return "Do not merge or close; Shyam merges passed PRs himself." + NO_LATER_MERGE


def build_gate_brief(settings, repo, issue, number, head, publisher, base="main", fast_forward_main=True, ascend_override=None, proof=None, proof_path=None, proof_state=None, prompt=False, json_verdict=False, partial=None, sizes=None):
    import proof_file
    mode = merge_mode(repo, settings, ascend_override)
    merge = (PROMPT_NO_MERGE + NO_LATER_MERGE if prompt else
             "Ascend repo: do not merge; stop at the verdict." if mode == "ascend" else
             f"If and only if CHECK and VERDICT are PASS on {head}, run `gh pr merge {number} -R {repo} --squash --match-head-commit {head}`; report the merge commit or refusal.")
    provides_ask = (f"Verify every Provides claim from the ticket on head {head}. A ticket with no Provides section has "
                    f"no claims, so it passes this check trivially. Include the exact line `PROVIDES: PASS {head}` before "
                    f"the final CHECK and VERDICT lines whenever every claim holds, and `PROVIDES: FAIL {head}` with "
                    f"`VERDICT: FAIL` when one does not. A PASS reply without the PROVIDES line is read as no verdict.")
    lane = mode == "lane" and not prompt
    if lane:
        merge = ("Do not merge or fast-forward main: the lane does both on your verdict. Nothing closes the issue." if partial is not None else
                 "Do not merge, close the issue or fast-forward main: the lane does all three on your verdict.") + NO_LATER_MERGE
    fast_forward = ("" if mode == "ascend" or lane or not fast_forward_main else
                    " Only when that merge produced a merge commit, fast-forward this repository's local main to origin/main and never force: "
                    "find the worktree that has main checked out in `git worktree list` and run `git fetch origin` then "
                    "`git merge --ff-only origin/main` there; when no worktree has main checked out, run `git fetch origin main:main`. "
                    "Report `git rev-parse main origin/main` (one hash twice) or the exact refusal. Fast-forward no other repository.")
    close = ("" if lane else
             PROMPT_CLOSE_NOTHING if prompt else
             " Ascend repo: do not close the issue." if mode == "ascend" else
             f" Only when that merge produced a merge commit, verify every Provides claim from the ticket on that merge commit and report the commit SHA, evidence and result for each claim. If any Provides claim is false, missing or unverified, close nothing and report the refusal. "
             f"Before the close, run the close checklist: `python3 coordinator/bin/close_check.py --repo {repo} --pr {number}"
             + (f" --issue {issue}" if issue is not None else "") + "` (the coordinator's mac-ops checkout holds it). "
             "If it ends `RESULT: FAIL`, send the work back to the builder with the failing item it names, close nothing, and report the refusal. "
             f"Only after every Provides claim passes on the merge commit and the checklist passes, close the ticket: run `gh issue close {issue} -R {repo} --comment \"VERDICT: PASS. Merged via #{number} (<merge commit sha>).\"` with <merge commit sha> the merge commit you reported, or read it with `gh pr view {number} -R {repo} --json mergeCommit --jq .mergeCommit.oid` when the merge output did not give it. On VERDICT: FAIL, or when the merge did not happen, close nothing.")
    if partial is not None and close and not prompt and mode != "ascend":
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
    proof_text = proof_file.section(proof_state or (proof_file.FOUND if proof else proof_file.MISSING),
                                    proof, proof_path)
    if sizes:
        proof_text += "\n" + sizes
    message = f"""{label} {'review only' if prompt else 'review and merge'} · #{number} {head}
Type: review gate · finish in 4 minutes. Task: {task}
Read the {source} and diff only: `git fetch origin && git diff origin/{base}...{head}`. Check out nothing. Do NOT rerun the suite.
{check}
{proof_text}
Re-read prior gate findings and say whether each is resolved.
Tag findings critical, major, minor with file:line. Runtime changes outside the task, unrelated test weakening, circular proof and workflow files are major; secrets are critical.
List any test, selftest or fixture lines the PR deletes; a PR that removes test or selftest lines to satisfy a scope or size rule is a major finding.
{GATE_BAR}
{ANSWER_FORMAT}
Reconfirm the PR head is {head}; otherwise CHECK: FAIL. End `CHECK: PASS {head}` or `CHECK: FAIL {head}`, then exactly `VERDICT: PASS` or `VERDICT: FAIL`, as plain text with no markdown and no sentence after them.
{manual_gate_ending() if mode == "manual" else merge + fast_forward + close} {provides_ask} Never call emp. Never print secrets."""
    if not fast_forward_main and mode != "manual":
        message = message.replace(" Never call emp. Never print secrets.", "\nNever call emp. Never print secrets.")
    if json_verdict:
        message += "\n" + JSON_VERDICT_ASK
    return message
