#!/usr/bin/env python3
"""Check the personal agent harness manifesto status table (P18, MO-1297 / #1023).

Refuses any Proven row lacking a specific #844 result link, a numeric noise band
tied to that result, or an affirmative judge validation note. Also enforces that
all 27 principles (P1..P27) are listed once with a status in {Proven, Planned, Idea}.
"""

import argparse
import re
import sys
from pathlib import Path

DEFAULT_PATH = Path.home() / "Code" / "llmwiki" / "source" / "docs" / "reference" / "harness-manifesto.md"
VALID_STATUSES = ("Proven", "Planned", "Idea")
EXPECTED_IDS = [f"P{i}" for i in range(1, 28)]

ROW_RE = re.compile(r"^\|\s*(P\d+)\s*\|(.*)\|$")
RESULT_DEST_RE = re.compile(
    r"(?:https://github\.com/shyamsivakumar/(?:mac-ops|sams-llm-wiki)/(?:(?:blob|pull|commit)/[A-Za-z0-9._/#-]+|issues/\d+#issuecomment-\d+)"
    r"|(?:\./)?(?:evidence|coordinator/evals)/[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+)",
    re.I,
)
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def has_valid_result_link(evidence):
    if any(RESULT_DEST_RE.fullmatch(dest.strip("<>")) for dest in MD_LINK_RE.findall(evidence)):
        return True
    return any(RESULT_DEST_RE.fullmatch(tok.strip("`'\"(),;<>")) for tok in MD_LINK_RE.sub(" ", evidence).split())


NOISE_NEG_RE = re.compile(r"\b(?:no|without|missing|unmeasured)\s+(?:noise(?:\s+band)?|paired_se|\bse\b|\bci\b)", re.I)
NOISE_VAL_RE = re.compile(
    r"(?:(?:±|\+/-)\s*\d+(?:\.\d+)?|"
    r"(?:paired_se|2\s*\*\s*se|noise(?:\s+band)?|\bse\b|\bci\b)\s*(?:=|:|of)?\s*[+-]?\d+(?:\.\d+)?|"
    r"\d+(?:\.\d+)?\s*(?:pts?|pp|%)?\s*(?:paired_se|noise\s+band|\bse\b))",
    re.I,
)
JUDGE_NEG_RE = re.compile(
    r"\b(?:judge[^|;,.]{0,20}(?:not|un|never)\s*[- ]?(?:validated|verified|checked)|"
    r"(?:not|un|never)\s*[- ]?(?:validated|verified|checked)[^|;,.]{0,20}judge|"
    r"no\s+judge\s+validation)\b",
    re.I,
)
JUDGE_AFFIRM_RE = re.compile(
    r"(?:\bjudge\s+(?:validated|verified|checked)\b|"
    r"\b(?:shyam|human)[- ]validated\b|"
    r"\bvalidated\s+(?:against|by|with)\s+(?:shyam|human|judge)\b)",
    re.I,
)


def parse_manifesto(text):
    rows, errors = [], []
    seen = set()
    for lineno, raw in enumerate(text.splitlines(), 1):
        match = ROW_RE.match(raw.strip())
        if not match:
            continue
        pid = match.group(1)
        cells = [cell.strip() for cell in match.group(2).split("|")]
        if len(cells) < 4:
            errors.append(f"line {lineno}: {pid} row must have Principle, Status, Ticket, Evidence columns")
            continue
        principle, status, ticket, evidence = cells[0], cells[1], cells[2], "|".join(cells[3:]).strip()
        if pid in seen:
            errors.append(f"line {lineno}: duplicate principle {pid}")
        seen.add(pid)
        if status not in VALID_STATUSES:
            errors.append(f"line {lineno}: {pid} has invalid status {status!r}")
        rows.append((lineno, pid, principle, status, ticket, evidence))
    missing = [pid for pid in EXPECTED_IDS if pid not in seen]
    extra = sorted(seen - set(EXPECTED_IDS))
    if missing:
        errors.append(f"missing principles: {', '.join(missing)}")
    if extra:
        errors.append(f"unexpected principles: {', '.join(extra)}")
    return rows, errors


def check_manifesto(path):
    target = Path(path)
    if not target.is_file():
        return {status: 0 for status in VALID_STATUSES}, [f"manifesto file not found: {target}"]
    rows, errors = parse_manifesto(target.read_text(encoding="utf-8"))
    counts = {status: 0 for status in VALID_STATUSES}
    for lineno, pid, _, status, _, evidence in rows:
        if status in counts:
            counts[status] += 1
        if status != "Proven":
            continue
        missing = []
        if not re.search(r"#844\b", evidence) or not has_valid_result_link(evidence):
            missing.append("#844 evidence link")
        cleaned = re.sub(r"#\d+\b", "", evidence)
        if NOISE_NEG_RE.search(cleaned) or not NOISE_VAL_RE.search(cleaned):
            missing.append("numeric noise band")
        if JUDGE_NEG_RE.search(evidence) or not JUDGE_AFFIRM_RE.search(evidence):
            missing.append("affirmative judge validation note")
        if missing:
            errors.append(f"line {lineno}: {pid} marked Proven without {', '.join(missing)}")
    return counts, errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", default=str(DEFAULT_PATH), help="Path to harness-manifesto.md")
    args = parser.parse_args(argv)
    counts, errors = check_manifesto(args.path)
    summary = f"{counts['Proven']} Proven, {counts['Planned']} Planned, {counts['Idea']} Idea"
    if errors:
        print(f"MANIFESTO_FAIL: {summary}", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(f"MANIFESTO_OK: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
