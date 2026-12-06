from __future__ import annotations

from collections.abc import Mapping, MutableMapping, Sequence
import json
import re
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
