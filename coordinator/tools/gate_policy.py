import json
import os
import subprocess
import sys
from pathlib import Path

# The modules below live next to this file. A caller that loads this file
# by path does not put that directory on the path.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

if __package__:
    from . import core_policy
else:
    import core_policy
from answer_format import ANSWER_FORMAT
from gate_bar import GATE_BAR
from gate_reply import (JSON_BLOCK as JSON_BLOCK, complete_pass as complete_pass,
                        evidence_lines as evidence_lines, minor_only_pass as minor_only_pass,
                        parse_verdict as parse_verdict, read_verdict as read_verdict)
reply_verdict = core_policy.verdict

LANE_REPOS = list(core_policy.LANE_REPOS)
PERSONAL_OWNER, ASCEND_PARTS = core_policy.PERSONAL_OWNER, core_policy.ASCEND_PARTS


def merge_repos():
    for candidate in (Path(_BIN_DIR).parent / "config" / "tickets.json", Path.home() / ".coordinator" / "tickets.json"):
        if candidate.exists():
            return list(json.loads(candidate.read_text())["repos"])
    raise FileNotFoundError("tickets.json not found next to the module or in ~/.coordinator")


MERGE_REPOS = merge_repos()
NO_LATER_MERGE, CHECK_RECORD = core_policy.NO_LATER_MERGE, core_policy.CHECK_RECORD
check_records_required, check_record_count, verdict = (
    core_policy.check_records_required, core_policy.check_record_count, core_policy.gate_verdict)
PARTIAL_LINE, PARTIAL_WORD, PARTIAL_TITLE = core_policy.PARTIAL_LINE, core_policy.PARTIAL_WORD, core_policy.PARTIAL_TITLE
LEFT_HEADING, NEXT_HEADING = core_policy.LEFT_HEADING, core_policy.NEXT_HEADING
ACCEPTANCE_HEADING, ACCEPTANCE_ITEM = core_policy.ACCEPTANCE_HEADING, core_policy.ACCEPTANCE_ITEM
ACCEPTANCE_ASK, PARTIAL_MARKER_ASK = core_policy.ACCEPTANCE_ASK, core_policy.PARTIAL_MARKER_ASK
CLOSING_WORD, CLOSING_URL = core_policy.CLOSING_WORD, core_policy.CLOSING_URL
SIZE_EXCLUDED_PREFIXES, RECUT_LINES, PARTIAL_MIN_LINES = core_policy.SIZE_EXCLUDED_PREFIXES, core_policy.RECUT_LINES, core_policy.PARTIAL_MIN_LINES
PARTIAL_ASK, PARTIAL_PROVIDES = core_policy.PARTIAL_ASK, core_policy.PARTIAL_PROVIDES


DELETION_ONLY_UNWIRE_MAX, STRICT_SIZE_REPOS = core_policy.DELETION_ONLY_UNWIRE_MAX, core_policy.STRICT_SIZE_REPOS
_EMPTY_LEFT, _TILDE_BLOCK, _UNCLOSED_TICK, _HTML_COMMENT = (
    core_policy._EMPTY_LEFT, core_policy._TILDE_BLOCK, core_policy._UNCLOSED_TICK, core_policy._HTML_COMMENT)
acceptance_items, partial_claim, _left_for_later_section = (
    core_policy.acceptance_items, core_policy.partial_claim, core_policy._left_for_later_section)
closing_issue_refs, partial_closing_refs = core_policy.closing_issue_refs, core_policy.partial_closing_refs
is_test_file, counted_code_file, _patch_lines = core_policy.is_test_file_entry, core_policy.counted_code_file, core_policy._patch_lines
moved_lines, code_size, size_numbers = core_policy.moved_lines, core_policy.code_size, core_policy.size_numbers
deletion_only_summary, is_deletion_only, _is_size_meta = (
    core_policy.deletion_only_summary, core_policy.is_deletion_only, core_policy._is_size_meta)
is_new_web_only, size_text, edited_proof_or_test = core_policy.is_new_web_only, core_policy.size_text, core_policy.edited_proof_or_test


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


partial_state, thread_is_gone, pass_lines = core_policy.partial_state, core_policy.thread_is_gone, core_policy.pass_lines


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


JSON_VERDICT_ASK, report_for_builder = core_policy.JSON_VERDICT_ASK, core_policy.report_for_builder
PROMPT_SCOPE, brief_base = core_policy.PROMPT_SCOPE, core_policy.brief_base
SHYAM_REVIEW_LABEL, SHYAM_REVIEW_HOLD, has_shyam_review_label = (
    core_policy.SHYAM_REVIEW_LABEL, core_policy.SHYAM_REVIEW_HOLD, core_policy.has_shyam_review_label)
brief_merger, manual_gate_ending = core_policy.brief_merger, core_policy.manual_gate_ending
GATE_REVIEW_RULES, MAC_OPS_SIZE_BAR = core_policy.GATE_REVIEW_RULES, core_policy.MAC_OPS_SIZE_BAR
gate_writes_tests, gate_brief_prefix, gate_brief_prefix_sha, ui_visual_required = (
    core_policy.gate_writes_tests, core_policy.gate_brief_prefix, core_policy.gate_brief_prefix_sha, core_policy.ui_visual_required)


def merge_mode(repo, settings, ascend=None, manual=False):
    return core_policy.merge_mode(repo, settings, ascend, manual, merge_repos=MERGE_REPOS, personal_owner=PERSONAL_OWNER, ascend_parts=ASCEND_PARTS)


def build_gate_brief(settings, repo, issue, number, head, publisher, base="main", fast_forward_main=True, ascend_override=None, proof=None, proof_path=None, proof_state=None, prompt=False, json_verdict=False, partial=None, sizes=None, manual=False, acceptance=None, ui_visual=False):
    import proof_file
    return core_policy.build_gate_brief(
        settings, repo, issue, number, head, publisher, base=base, fast_forward_main=fast_forward_main,
        ascend_override=ascend_override, proof=proof, proof_path=proof_path,
        proof_state=proof_state or (proof_file.FOUND if proof else proof_file.MISSING), prompt=prompt,
        json_verdict=json_verdict, partial=partial, sizes=sizes, manual=manual, acceptance=acceptance,
        ui_visual=ui_visual,
        merge_repos=MERGE_REPOS, personal_owner=PERSONAL_OWNER, ascend_parts=ASCEND_PARTS,
        answer_format=ANSWER_FORMAT, gate_bar=GATE_BAR, proof_section=proof_file.section, proof_missing=proof_file.MISSING,
    )
