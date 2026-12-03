from __future__ import annotations

import json
import re
from typing import NamedTuple

from lane_briefs import OPEN_FINDINGS_NONE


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


def read(reply: str, head: str | None, provides: bool = True) -> Reading:
    """Read the reported verdict and whether its proof permits a pass on head."""
    final = verdict(reply)
    data = parse_verdict(reply)
    if data:
        outcome = data["verdict"] if final in (None, data["verdict"]) else "CONFLICT"
        findings = data["findings"]
    else:
        outcome = final
        findings = [{"severity": s, "path": p, "line": int(l), "text": t.strip()}
                    for s, p, l, t in re.findall(r"\[(critical|major|minor)\]\s+(\S+?):(\d+)(.*)", reply)]

    if not head:
        return Reading(outcome, False, findings, False, False)
    lines = [line.rstrip() for line in reply.splitlines() if line.strip()]
    check = f"CHECK: PASS {head}"
    proof = f"PROVIDES: PASS {head}"
    plain = [re.sub(r"[*`_]", "", line) for line in lines]
    only_minor = (final == outcome == "FAIL" and data is not None and bool(findings)
                  and all(f["severity"] == "minor" for f in findings)
                  and check in plain and (not provides or proof in plain)
                  and not any(line.startswith(("CHECK: FAIL", "PROVIDES: FAIL")) for line in plain))
    complete = only_minor or (final == outcome == "PASS" and check in lines and (not provides or proof in lines))
    none_listed = (data["verdict"] == "FAIL" and not findings if data is not None
                   else lines[-2:] == [OPEN_FINDINGS_NONE, "VERDICT: FAIL"])
    no_open = none_listed and check in lines and not any(line.startswith("CHECK: FAIL") for line in lines)
    return Reading(outcome, complete, findings, only_minor, no_open)


def read_verdict(report):
    reading = read(report, None)
    return reading.verdict, reading.findings


def minor_only_pass(reply, head, provides=True):
    return read(reply, head, provides).only_minor


def complete_pass(reply, head, provides=True):
    return read(reply, head, provides).complete
