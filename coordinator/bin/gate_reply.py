from __future__ import annotations

if __package__:
    from . import core_policy
else:
    import core_policy

OPEN_FINDINGS_NONE = core_policy.OPEN_FINDINGS_NONE
EVIDENCE_STATUS = core_policy.EVIDENCE_STATUS
JSON_BLOCK = core_policy.JSON_BLOCK
Reading = core_policy.Reading

verdict = core_policy.verdict
evidence_lines = core_policy.evidence_lines
evidence_statuses = core_policy.evidence_statuses
valid_finding = core_policy.valid_finding
parse_verdict = core_policy.parse_verdict
_outcome_and_findings = core_policy._outcome_and_findings
read_verdict = core_policy.read_verdict


def read(reply: str, head: str | None, provides: bool = True) -> Reading:
    return core_policy.read(reply, head, provides, open_findings_none=OPEN_FINDINGS_NONE)


def minor_only_pass(reply, head, provides=True):
    return read(reply, head, provides).only_minor


def complete_pass(reply, head, provides=True):
    return read(reply, head, provides).complete


__all__ = [
    "EVIDENCE_STATUS",
    "JSON_BLOCK",
    "OPEN_FINDINGS_NONE",
    "Reading",
    "complete_pass",
    "evidence_lines",
    "evidence_statuses",
    "minor_only_pass",
    "parse_verdict",
    "read",
    "read_verdict",
    "valid_finding",
    "verdict",
]
