#!/usr/bin/env python3
"""Check the personal agent harness manifesto status table (P18, MO-1297 / #1023).

Refuses any Proven row lacking a #844 evidence link, a noise band, or a judge
validation note. Also enforces that all 27 principles (P1..P27) are listed once
with a valid status in {Proven, Planned, Idea}.
"""

import argparse
import re
import sys
from pathlib import Path

DEFAULT_PATH = Path.home() / "Code" / "llmwiki" / "source" / "docs" / "reference" / "harness-manifesto.md"
VALID_STATUSES = ("Proven", "Planned", "Idea")
EXPECTED_IDS = [f"P{i}" for i in range(1, 28)]

ROW_RE = re.compile(r"^\|\s*(P\d+)\s*\|(.*)\|$")
LINK_RE = re.compile(r"(?:https?://\S+|evidence/\S+|runs\.md|climb_log\.jsonl|\[[^\]]+\]\([^)]+\))", re.I)
NOISE_RE = re.compile(r"(?:noise|paired_se|\bse\b|±|\+/-|\bci\b).*\d|\d.*(?:noise|paired_se|\bse\b|±|\+/-|\bci\b)", re.I)
JUDGE_RE = re.compile(r"(?:judge[^|]{0,40}valid|valid[^|]{0,40}judge|shyam[^|]{0,40}valid|\btpr\b|\btnr\b)", re.I)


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
    text = target.read_text(encoding="utf-8")
    rows, errors = parse_manifesto(text)
    counts = {status: 0 for status in VALID_STATUSES}
    for lineno, pid, _, status, _, evidence in rows:
        if status in counts:
            counts[status] += 1
        if status != "Proven":
            continue
        missing = []
        if not re.search(r"#844\b", evidence) or not LINK_RE.search(evidence):
            missing.append("#844 evidence link")
        if not NOISE_RE.search(evidence):
            missing.append("noise band")
        if not JUDGE_RE.search(evidence):
            missing.append("judge validation note")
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
