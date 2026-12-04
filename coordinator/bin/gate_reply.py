from __future__ import annotations

import json
import re
from typing import NamedTuple

from lane_briefs import OPEN_FINDINGS_NONE
from pr_refs import FENCED_BLOCK


class Reading(NamedTuple):
    verdict: str | None
    complete: bool
    findings: list[dict]
    only_minor: bool
    no_open_findings: bool


def verdict(report):
    lines = [line for line in report.splitlines() if line.strip()]
    match = lines and re.match(r"VERDICT:\s*(PASS|FAIL)\b", re.sub(r"[*`_]", "", lines[-1]))
    return match.group(1) if match else None


EVIDENCE_STATUS = re.compile(r"(?m)^[ \t]*(CHECK|PROVIDES):[ \t]+(PASS|FAIL)\b(?:[ \t]+([0-9a-f]{40})\b)?")


def evidence_lines(reply):
    return [line.rstrip() for line in FENCED_BLOCK.sub("\n", reply or "").splitlines()]


def evidence_statuses(lines, head=None):
    markers = EVIDENCE_STATUS.findall(re.sub(r"[*`_]", "", "\n".join(lines)))
    if head is None:
        passed_heads = {sha for _, outcome, sha in markers if outcome == "PASS" and sha}
        head = next(iter(passed_heads)) if len(passed_heads) == 1 else None
    return {(tag, outcome) for tag, outcome, sha in markers if not head or not sha or sha == head}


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


def _outcome_and_findings(report, outcome, data, statuses):
    if data:
        outcome, findings = (data["verdict"] if outcome in (None, data["verdict"]) else "CONFLICT", data["findings"])
    else:
        findings = [{"severity": s, "path": p, "line": int(l), "text": t.strip()}
                    for s, p, l, t in re.findall(r"\[(critical|major|minor)\]\s+(\S+?):(\d+)(.*)", report)]
    if outcome in ("PASS", "FAIL"):
        if any(status == "FAIL" and (outcome == "PASS" or (tag, "PASS") in statuses)
               for tag, status in statuses):
            outcome = "CONFLICT"
    return outcome, findings


def read_verdict(report, head=None):
    return _outcome_and_findings(report, verdict(report), parse_verdict(report),
                                 evidence_statuses(evidence_lines(report), head))


def read(reply: str, head: str | None, provides: bool = True) -> Reading:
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
                   else raw[-2:] == [OPEN_FINDINGS_NONE, "VERDICT: FAIL"])
    no_open = none_listed and check in raw and not any(line.startswith("CHECK: FAIL") for line in raw)
    decision = "PASS" if complete else "FAIL" if terminal == "FAIL" else None
    return Reading(decision, complete, findings, only_minor, no_open)


def minor_only_pass(reply, head, provides=True):
    return read(reply, head, provides).only_minor


def complete_pass(reply, head, provides=True):
    return read(reply, head, provides).complete
