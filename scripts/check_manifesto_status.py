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
    return any(RESULT_DEST_RE.fullmatch(tok.strip("`'\"(),;<>:")) for tok in MD_LINK_RE.sub(" ", evidence).split())


NOISE_NEG_RE = re.compile(r"\b(?:no|without|missing|unmeasured)\s+(?:noise(?:\s+band)?|paired_se|\bse\b|\bci\b)", re.I)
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


START = r"(?<![A-Za-z0-9_.,+-=:])"
NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?"
END = r"(?![A-Za-z0-9_.]|,\d)"
LIFT_VAL_RE = re.compile(rf"\blift\s*(?:=|:|of)?\s*(?P<val>[+-]?{NUM}){END}", re.I)
HELDOUT_RE = re.compile(r"\bheld[\s-]?out\b", re.I)
NON_HELDOUT_RE = re.compile(r"\b(?:train(?:ing)?|dev|overall|total|pending|tbd|todo|unmeasured|missing)\b", re.I)
SE_VAL_RE = re.compile(rf"(?:\bpaired_se\b|\bse\b)\s*(?:=|:|of)?\s*({NUM}){END}|{START}({NUM}){END}\s*(?:pts?|pp|%)?\s*(?:paired_se|\bse\b)(?!\s*(?:=|:|of\b))", re.I)
BAND_VAL_RE = re.compile(rf"(?:(?:±|\+/-)\s*({NUM}){END}|(?:2\s*\*\s*(?:paired_)?se|min_detectable_lift|noise(?:\s+band)?|\bci\b)\s*(?:=|:|of)?\s*({NUM}){END}|{START}({NUM}){END}\s*(?:pts?|pp|%)?\s*noise\s+band(?!\s*(?:=|:|of\b)))", re.I)


def _num(s):
    return float(s.replace(",", ""))


def lift_beats_noise(cleaned):
    if NOISE_NEG_RE.search(cleaned):
        return False
    heldout = []
    for clause in re.split(r"(?:[;\n|]+|\.(?=\s|$))", cleaned):
        for m in LIFT_VAL_RE.finditer(clause):
            prefix = clause[:m.start()]
            ho = list(HELDOUT_RE.finditer(prefix))
            if not ho:
                continue
            after_ho = prefix[ho[-1].end():]
            if NON_HELDOUT_RE.search(after_ho):
                continue
            heldout.append(_num(m.group("val")))
    if not heldout:
        return False
    thresholds = [_num(next(g for g in m.groups() if g is not None)) for m in BAND_VAL_RE.finditer(cleaned)]
    thresholds += [2.0 * _num(next(g for g in m.groups() if g is not None)) for m in SE_VAL_RE.finditer(cleaned)]
    if not thresholds:
        return False
    req = max(thresholds)
    return all(v > 0 and v > req for v in heldout)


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
        if not lift_beats_noise(cleaned):
            missing.append("lift above numeric noise band")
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
