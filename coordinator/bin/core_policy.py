from __future__ import annotations

from collections.abc import Collection, Mapping, MutableMapping, Sequence
from datetime import datetime
import json
import random
import re
import time
from typing import Any, NamedTuple

GATE_ROUND_CAP = 3
OPEN_FINDINGS_NONE = "Open critical or major findings: none"
_FENCED_BLOCK = re.compile(r"(?s)```.*?```")
EVIDENCE_STATUS = re.compile(r"(?m)^[ \t]*(CHECK|PROVIDES):[ \t]+(PASS|FAIL)\b(?:[ \t]+([0-9a-f]{40})\b)?")
JSON_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)

class Reading(NamedTuple):
    verdict: str | None
    complete: bool
    findings: list[dict[str, Any]]
    only_minor: bool
    no_open_findings: bool

def _round_key(repo: str, number: int) -> str:
    return f"rounds:{repo}#{number}"

def _merge_fail_heads(repo: str, number: int, ledger: Mapping[str, Any]) -> set[str]:
    prefix = f"merge-pass:{repo}#{number}:"
    return {h for k, v in ledger.items() if v == "FAIL" and k.startswith(prefix) and (h := k[len(prefix):].split(":", 1)[0])}

def _tagged_heads(repo: str, number: int, ledger: Mapping[str, Any], *tags: str) -> set[str]:
    return {k[len(p):] for t in tags for p in (f"{t}:{repo}#{number}:",) for k in ledger if k.startswith(p) and k[len(p):]}

def _failed_heads(repo: str, number: int, ledger: Mapping[str, Any]) -> set[str]:
    return _tagged_heads(repo, number, ledger, "fix", "failed") | _merge_fail_heads(repo, number, ledger)

def failed_reviews(repo: str, number: int, ledger: Mapping[str, Any]) -> tuple[int | None, Any]:
    state = ledger.get(_round_key(repo, number), {"count": 0})
    count = state.get("count") if isinstance(state, dict) else None
    if not isinstance(count, int) or type(count) is not int or count < 0:
        return None, None
    return max(count, len(_failed_heads(repo, number, ledger))), state.get("head")

def rounds(repo: str, number: int, ledger: Mapping[str, Any]) -> int | None:
    return failed_reviews(repo, number, ledger)[0]

def used(repo: str, number: int, ledger: Mapping[str, Any], extra: int = 0, *, cap: int = GATE_ROUND_CAP) -> bool:
    count = rounds(repo, number, ledger)
    return count is None or count >= cap + (extra if type(extra) is int and extra > 0 else 0)

def record_failed(repo: str, number: int, head: str, ledger: MutableMapping[str, Any],
                  *, cap: int = GATE_ROUND_CAP) -> tuple[int | None, bool]:
    state = ledger.get(_round_key(repo, number), {"count": 0})
    raw_count = state.get("count") if isinstance(state, dict) else None
    if not isinstance(raw_count, int) or type(raw_count) is not int or raw_count < 0:
        return None, False
    recorded, merge_fails = _tagged_heads(repo, number, ledger, "fix", "failed"), _merge_fail_heads(repo, number, ledger)
    seen = recorded | merge_fails
    before = max(raw_count, len(seen))
    if state.get("head") == head or head in recorded:
        return before, False
    recorded_count = max(raw_count, len(recorded)) + 1
    if merge_fails:
        ledger[f"failed:{repo}#{number}:{head}"] = True
    ledger[_round_key(repo, number)] = {"count": recorded_count, "head": head}
    after = max(recorded_count, len(seen | {head}))
    return after, after > before or (raw_count == 0 and after >= cap)

def verdict(report: str) -> str | None:
    lines = [line for line in report.splitlines() if line.strip()]
    match = re.match(r"VERDICT:\s*(PASS|FAIL)\b", re.sub(r"[*`_]", "", lines[-1])) if lines else None
    return match.group(1) if match else None

def evidence_lines(reply: str | None) -> list[str]:
    return [line.rstrip() for line in _FENCED_BLOCK.sub("\n", reply or "").splitlines()]

def evidence_statuses(lines: Sequence[str], head: str | None = None) -> set[tuple[str, str]]:
    markers: list[tuple[str, str, str]] = EVIDENCE_STATUS.findall(re.sub(r"[*`_]", "", "\n".join(lines)))
    if head is None:
        passed_heads = {sha for _, outcome, sha in markers if outcome == "PASS" and sha}
        head = next(iter(passed_heads)) if len(passed_heads) == 1 else None
    return {(tag, outcome) for tag, outcome, sha in markers if not head or not sha or sha == head}

def valid_finding(entry: Any) -> bool:
    return (isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in ("severity", "path", "text"))
            and "line" in entry
            and (entry["line"] is None or (isinstance(entry["line"], int) and not isinstance(entry["line"], bool))))

def parse_verdict(report: str) -> dict[str, Any] | None:
    for block in reversed(JSON_BLOCK.findall(report)):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if (isinstance(data, dict) and data.get("verdict") in ("PASS", "FAIL")
                and isinstance(data.get("findings"), list) and all(valid_finding(f) for f in data["findings"])):
            return data
    return None

def _outcome_and_findings(report: str, outcome: str | None, data: dict[str, Any] | None,
                          statuses: set[tuple[str, str]]) -> tuple[str | None, list[dict[str, Any]]]:
    if data:
        verdict_val, findings = str(data["verdict"]), list(data["findings"])
        outcome = verdict_val if outcome in (None, verdict_val) else "CONFLICT"
    else:
        findings = [{"severity": s, "path": p, "line": int(line_no), "text": t.strip()}
                    for s, p, line_no, t in re.findall(r"\[(critical|major|minor)\]\s+(\S+?):(\d+)(.*)", report)]
    if outcome in ("PASS", "FAIL"):
        if any(status == "FAIL" and (outcome == "PASS" or (tag, "PASS") in statuses) for tag, status in statuses):
            outcome = "CONFLICT"
    return outcome, findings

def read_verdict(report: str, head: str | None = None) -> tuple[str | None, list[dict[str, Any]]]:
    return _outcome_and_findings(report, verdict(report), parse_verdict(report),
                                 evidence_statuses(evidence_lines(report), head))

def read(reply: str, head: str | None, provides: bool = True,
         *, open_findings_none: str = OPEN_FINDINGS_NONE) -> Reading:
    final, data = verdict(reply), parse_verdict(reply)
    lines = evidence_lines(reply)
    statuses = evidence_statuses(lines, head or None)
    outcome, findings = _outcome_and_findings(reply, final, data, statuses)
    terminal = final if final == outcome else None
    if not head:
        return Reading(terminal, False, findings, False, False)
    check, proof = f"CHECK: PASS {head}", f"PROVIDES: PASS {head}"
    plain = [re.sub(r"[*`_]", "", line) for line in lines]
    only_minor = (terminal == "FAIL" and data is not None and bool(findings)
                  and all(f["severity"] == "minor" for f in findings)
                  and check in plain and (not provides or proof in plain)
                  and not any(status == "FAIL" for _, status in statuses))
    complete = only_minor or (terminal == "PASS" and check in lines and (not provides or proof in lines))
    raw = [line.rstrip() for line in reply.splitlines() if line.strip()]
    none_listed = (data["verdict"] == "FAIL" and not findings if data is not None
                   else raw[-2:] == [open_findings_none, "VERDICT: FAIL"])
    no_open = none_listed and check in raw and not any(line.startswith("CHECK: FAIL") for line in raw)
    decision = "PASS" if complete else "FAIL" if terminal == "FAIL" else None
    return Reading(decision, complete, findings, only_minor, no_open)

def minor_only_pass(reply: str, head: str | None, provides: bool = True) -> bool:
    return read(reply, head, provides).only_minor

def complete_pass(reply: str, head: str | None, provides: bool = True) -> bool:
    return read(reply, head, provides).complete

CHECK_RECORD = re.compile(r"CHECK RECORD: ([0-9a-f]{40}) (\S[^|]*?) \| (passed|failed|not run)")
VOTERS, AGREE, LINE_WINDOW, VOTER_WAIT_HOURS = 3, 2, 5, 2
BLOCKING: tuple[str, ...] = ("critical", "major")
JSON_VERDICT_ASK = (
    "Machine-readable verdict. Before the final CHECK and VERDICT lines, post exactly one fenced json block, and only one:\n\n```json\n"
    '{"verdict": "PASS", "findings": [{"id": "F1", "severity": "major", "bar_clause": "the bar line this finding breaks", "path": "file/that/changed.py", "line": 42, "text": "what is wrong, in one sentence", "fixed_when": "the check that proves it is fixed"}]}\n'
    '```\n\n- "verdict" is "PASS" or "FAIL" and must match the VERDICT line.\n'
    '- "findings" holds one entry per finding, in the order you list them in prose. Use an empty list when there are none.\n'
    '- Every entry carries all seven keys: id, severity, bar_clause, path, line, text, fixed_when. Use "n/a" for path and null for line when a finding has no file.\n'
    "- Follow the block with a one-line prose summary of the verdict.\n- The VERDICT line stays last, after the json block and the summary."
)

def check_record_count(report: str, head: str, names: Collection[str] | None = None) -> int:
    records: set[str] = set()
    for line in evidence_lines(report):
        if line.startswith("CHECK RECORD:"):
            row = CHECK_RECORD.fullmatch(line)
            if not row or row.group(1) != head or row.group(3) != "passed" or (names is not None and row.group(2) not in names):
                return 0
            records.add(row.group(2))
    return len(records)

def voter_args(args: Mapping[str, Any], key: str, paths: Sequence[str],
               *, voters: int = VOTERS, json_verdict_ask: str = JSON_VERDICT_ASK) -> list[dict[str, Any]]:
    ballots: list[dict[str, Any]] = []
    for number in range(1, voters + 1):
        order = random.Random(f"{key}:{number}").sample(paths, len(paths))
        ordered = "\nReview the changed files in this order: " + ", ".join(order) if order else ""
        ballot: dict[str, Any] = {**args, "message": args["message"] + ordered + "\n" + json_verdict_ask}
        if number > 1:
            ballot["clientRequestId"] = "vote:" + key.removeprefix("gate:") + f":{number}"
            ballot["title"] = f"{args['title']} vote {number}"
        ballots.append(ballot)
    return ballots

def replied_epoch(replied_at: str | None) -> float | None:
    return datetime.fromisoformat(replied_at.replace("Z", "+00:00")).timestamp() if replied_at else None

def overdue(since: float, *, now: float | None = None, wait_hours: float = VOTER_WAIT_HOURS) -> bool:
    return (time.time() if now is None else now) - since >= wait_hours * 3600

def vote_threads(receipts: Mapping[str, Any], key: str, *, base: str | None = None) -> list[Any]:
    prefix = "vote:" + key.removeprefix("gate:") + ":"
    voters = [thread for name, thread in sorted(receipts.items()) if name.startswith(prefix)]
    if base is not None:
        current = receipts.get(key)
        if any(name.startswith(key + ":") and ":retry:" in name and thread == current for name, thread in receipts.items()):
            return []
        voters = [thread for thread in dict.fromkeys(voters) if receipts.get(f"base:{thread}") == base]
    return voters

def same(a: Mapping[str, Any], b: Mapping[str, Any], *, line_window: int = LINE_WINDOW) -> bool:
    if a["severity"] != b["severity"] or a["path"] != b["path"]:
        return False
    return a["line"] is b["line"] if a["line"] is None or b["line"] is None else bool(abs(a["line"] - b["line"]) <= line_window)

def survivors(finding_lists: Sequence[Sequence[dict[str, Any]]], *, agree: int = AGREE,
              line_window: int = LINE_WINDOW) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for findings in finding_lists:
        for finding in findings:
            if (not any(same(finding, other, line_window=line_window) for other in kept)
                    and sum(any(same(finding, other, line_window=line_window) for other in theirs) for theirs in finding_lists) >= agree):
                kept.append(finding)
    return kept

def own_line(report: str, tag: str, head: str) -> str | None:
    match = re.search(rf"(?m)^{tag}: (PASS|FAIL) {head}\s*$", report)
    return match.group(1) if match else None

def counts(report: str, outcome: str | None, head: str) -> bool:
    return (parse_verdict(report) is not None and outcome in ("PASS", "FAIL")
            and None not in (own_line(report, "CHECK", head), own_line(report, "PROVIDES", head)))

def merge_reports(reports: Sequence[str], head: str, *, check_names: Collection[str] | None = None,
                  agree: int = AGREE, line_window: int = LINE_WINDOW,
                  blocking: Collection[str] = BLOCKING) -> str:
    counted = [(r, outcome, findings) for r in reports for outcome, findings in (read_verdict(r),) if counts(r, outcome, head)]
    if len(counted) < agree:
        return "" if check_names is not None else (
            f"Merged gate review of {len(reports)} reports on {head}: only {len(counted)} carried a JSON verdict block "
            "with its own CHECK and PROVIDES lines for this head.\nVERDICT: FAIL"
        )
    kept = survivors([findings for _, _, findings in counted], agree=agree, line_window=line_window)
    unparsed = sum(1 for _, outcome, findings in counted if outcome == "FAIL" and not findings)
    mechanical = {tag: "PASS" if sum(own_line(r, tag, head) == "PASS" for r, _, _ in counted) >= agree else "FAIL"
                  for tag in ("PROVIDES", "CHECK")}
    failed = unparsed >= agree or "FAIL" in mechanical.values() or any(f["severity"] in blocking for f in kept)
    lines = [f"Merged gate review of {len(counted)} reports on {head}: a finding stays when {agree} agree on file, line within {line_window} and severity."]
    for f in kept:
        where = f["path"] + (f":{f['line']}" if f["line"] is not None else "")
        lines.append(f"[{f['severity']}] {where} {f['text']}".rstrip())
    if unparsed >= agree:
        lines.append(f"{unparsed} reports ended FAIL without a finding line the merge could read.")
    if not failed and check_names is not None:
        cited = [ev for r, _, _ in counted for ev in (evidence_lines(r),)
                 if f"CHECK: PASS {head}" in ev and check_record_count(r, head, check_names)]
        if len(cited) < agree:
            return ""
        lines.extend(sorted({line for reply in cited for line in reply if line.startswith("CHECK RECORD:")}))
    lines += [f"{tag}: {mechanical[tag]} {head}" for tag in ("PROVIDES", "CHECK")]
    lines.append(f"VERDICT: {'FAIL' if failed else 'PASS'}")
    return "\n".join(lines)
