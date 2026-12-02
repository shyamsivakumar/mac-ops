#!/usr/bin/env python3
"""Check harness-manifesto.md status table (P18, MO-1297 / #1023, MO-1466 / #1413)."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_PATH = Path.home() / "Code" / "llmwiki" / "source" / "docs" / "reference" / "harness-manifesto.md"
DEFAULT_OWNER = "shyamsivakumar"
VALID_STATUSES = ("Shipped", "Proven", "Planned", "Idea")
EXPECTED_IDS = [f"P{i}" for i in range(1, 28)]

ROW_RE = re.compile(r"^\|\s*(P\d+)\s*\|(.*)\|$")
_SEG = r"[A-Za-z0-9_-](?:[A-Za-z0-9._-]*[A-Za-z0-9_-])?"
_EVIDENCE_REL = rf"(?:{_SEG}/)*{_SEG}"
_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
_REPO = r"[A-Za-z0-9_][A-Za-z0-9._-]*"
PR_REF_RE = re.compile(rf"(?!evidence/)(?!(?:pr|issue|issues|ticket)#)(?:(?P<owner>{_OWNER})/)?(?P<repo>{_REPO})#(?P<num>[1-9]\d*)", re.I)
PR_URL_RE = re.compile(rf"https://github\.com/(?P<owner>{_OWNER})/(?P<repo>{_REPO})/pull/(?P<num>[1-9]\d*)", re.I)
ISSUE_URL_RE = re.compile(rf"https://github\.com/{_OWNER}/(?P<repo>{_REPO})/issues/(?P<num>[1-9]\d*)", re.I)
RANGE_REF_RE = re.compile(rf"(?:{_OWNER}/)?(?P<repo>{_REPO})#(?P<start>[1-9]\d*)`?\s*[–—-]\s*`?#(?P<end>[1-9]\d*)", re.I)
SUPERSEDES_RE = re.compile(r"\b(?:supersedes|replaces)\b[^,;.)]*", re.I)
PR_NEG_RE = re.compile(
    r"\b(?:unmerged|not(?:\s+yet)?\s+merged|not-merged|closed\s+without\s+merg\w*|"
    r"(?:draft|open|pending|unmerged)\s+pr|pr\s+(?:is\s+)?(?:draft|open|unmerged|pending)|"
    r"(?:no|without|missing)\s+(?:merged\s+)?pr|"
    r"(?:issue|ticket)\s+(?:only\b|[`'\"(\[]*(?:[A-Za-z0-9._/-]*#\d+|https://)))\b", re.I,
)
PROOF_PATH_RE = re.compile(
    rf"(?:(?:\./)?evidence/{_EVIDENCE_REL}"
    rf"|https://github\.com/{_OWNER}/{_REPO}/blob/{_SEG}/evidence/{_EVIDENCE_REL}(?:#[A-Za-z0-9._-]+)?)", re.I,
)
RESULT_DEST_RE = re.compile(
    r"(?:https://github\.com/shyamsivakumar/(?:mac-ops|sams-llm-wiki)/(?:(?:blob|pull|commit)/[A-Za-z0-9._/#-]+|issues/\d+#issuecomment-\d+)"
    r"|(?:\./)?(?:evidence|coordinator/evals)/[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+)", re.I,
)
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
NOISE_NEG_RE = re.compile(r"\b(?:no|without|missing|unmeasured)\s+(?:noise(?:\s+band)?|paired_se|\bse\b|\bci\b)", re.I)
JUDGE_NEG_RE = re.compile(
    r"\b(?:judge[^|;,.]{0,20}(?:not|un|never)\s*[- ]?(?:validated|verified|checked)|"
    r"(?:not|un|never)\s*[- ]?(?:validated|verified|checked)[^|;,.]{0,20}judge|no\s+judge\s+validation)\b", re.I,
)
JUDGE_AFFIRM_RE = re.compile(
    r"(?:\bjudge\s+(?:validated|verified|checked)\b|\b(?:shyam|human)[- ]validated\b|"
    r"\bvalidated\s+(?:against|by|with)\s+(?:shyam|human|judge)\b)", re.I,
)

START = r"(?<![A-Za-z0-9_.,+-=:])"
NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?"
END = r"(?![A-Za-z0-9_.]|,\d)"
LIFT_VAL_RE = re.compile(rf"\blift\s*(?:=|:|of)?\s*(?P<val>[+-]?{NUM}){END}", re.I)
HELDOUT_RE = re.compile(r"\bheld[\s-]?out\b", re.I)
NON_HELDOUT_RE = re.compile(r"\b(?:train(?:ing)?|dev|overall|total|pending|tbd|todo|unmeasured|missing)\b", re.I)
SE_VAL_RE = re.compile(
    rf"(?:\bpaired_se\b|\bse\b)\s*(?:=|:|of)?\s*({NUM}){END}|"
    rf"{START}({NUM}){END}\s*(?:pts?|pp|%)?\s*(?:paired_se|\bse\b)(?!\s*(?:=|:|of\b))", re.I,
)
BAND_VAL_RE = re.compile(
    rf"(?:(?:±|\+/-)\s*({NUM}){END}|(?:2\s*\*\s*(?:paired_)?se|min_detectable_lift|noise(?:\s+band)?|\bci\b)\s*(?:=|:|of)?\s*({NUM}){END}|"
    rf"{START}({NUM}){END}\s*(?:pts?|pp|%)?\s*noise\s+band(?!\s*(?:=|:|of\b)))", re.I,
)


def has_valid_result_link(evidence):
    if any(RESULT_DEST_RE.fullmatch(dest.strip("<>")) for dest in MD_LINK_RE.findall(evidence)):
        return True
    return any(RESULT_DEST_RE.fullmatch(tok.strip("`'\"(),;<>:")) for tok in MD_LINK_RE.sub(" ", evidence).split())


def _clean_token(tok):
    return tok.lstrip("`'\"()[]<>:").rstrip(".`'\"()[]<>:")


def _evidence_tokens(evidence):
    for dest in MD_LINK_RE.findall(evidence):
        yield dest.strip("<>"), True
    for tok in re.split(r"[\s,;]+", MD_LINK_RE.sub(" ", evidence)):
        cleaned = _clean_token(tok)
        if cleaned:
            yield cleaned, False


def _ticket_refs(ticket):
    refs = set()
    for m in RANGE_REF_RE.finditer(ticket):
        start, end = int(m.group("start")), int(m.group("end"))
        if start <= end and end - start <= 1000:
            repo = m.group("repo").lower()
            refs.update((repo, n) for n in range(start, end + 1))
    for tok, is_link in _evidence_tokens(ticket):
        m = ISSUE_URL_RE.fullmatch(tok) or (None if is_link else PR_REF_RE.fullmatch(tok))
        if m:
            refs.add((m.group("repo").lower(), int(m.group("num"))))
    return refs


def is_pr_merged(owner, repo, num):
    try:
        proc = subprocess.run(
            ["gh", "api", f"repos/{owner}/{repo}/pulls/{num}"],
            capture_output=True, text=True, timeout=15,
        )
        data = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False
    if not isinstance(data, dict) or ("number" in data and data["number"] != num):
        return False
    return data.get("merged") is True or (isinstance(data.get("merged_at"), str) and bool(data["merged_at"]))


def has_shipped_pr(evidence, ticket="", pr_merged=None):
    check_pr = pr_merged or is_pr_merged
    ticket_refs = _ticket_refs(ticket) if ticket else set()
    for raw_clause in re.split(r"(?:[;\n|]+|\.(?=\s|$)|,(?=\s))", evidence):
        clause = SUPERSEDES_RE.sub(" ", raw_clause)
        unlinked = re.sub(r"\[([^\]]*)\]\([^)\s]+\)", r"\1", clause)
        prose = " ".join(
            tok for tok in re.split(r"[\s,;]+", unlinked)
            if not PROOF_PATH_RE.fullmatch(_clean_token(tok))
        )
        if PR_NEG_RE.search(prose):
            continue
        for tok, is_link in _evidence_tokens(clause):
            m = PR_URL_RE.fullmatch(tok) or (None if is_link else PR_REF_RE.fullmatch(tok))
            if not m:
                continue
            owner, repo, num = m.group("owner") or DEFAULT_OWNER, m.group("repo"), int(m.group("num"))
            if (repo.lower(), num) not in ticket_refs and check_pr(owner, repo, num):
                return True
    return False


def has_proof_path(evidence):
    return any(PROOF_PATH_RE.fullmatch(tok) for tok, _ in _evidence_tokens(evidence))


def format_summary(counts):
    parts = [f"{counts[s]} {s}" for s in ("Shipped", "Planned", "Idea")]
    if counts.get("Proven"):
        parts.append(f"{counts['Proven']} Proven")
    return ", ".join(parts)


def parse_manifesto(text):
    rows, errors, seen = [], [], set()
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


def _num(s):
    return float(s.replace(",", ""))


def _is_heldout_at(clause, pos):
    prefix = clause[:pos]
    ho = list(HELDOUT_RE.finditer(prefix))
    return bool(ho) and not NON_HELDOUT_RE.search(prefix[ho[-1].end():])


def lift_beats_noise(cleaned):
    if NOISE_NEG_RE.search(cleaned):
        return False
    found_heldout = False
    for clause in re.split(r"(?:[;\n|]+|\.(?=\s|$))", cleaned):
        clause_lifts = [_num(m.group("val")) for m in LIFT_VAL_RE.finditer(clause) if _is_heldout_at(clause, m.start())]
        if not clause_lifts:
            continue
        found_heldout = True
        clause_thresh, masked = [], list(clause)
        for m in BAND_VAL_RE.finditer(clause):
            if _is_heldout_at(clause, m.start()):
                clause_thresh.append(_num(next(g for g in m.groups() if g is not None)))
            masked[m.start():m.end()] = [" "] * (m.end() - m.start())
        masked_clause = "".join(masked)
        for m in SE_VAL_RE.finditer(masked_clause):
            if _is_heldout_at(masked_clause, m.start()):
                clause_thresh.append(2.0 * _num(next(g for g in m.groups() if g is not None)))
        if not clause_thresh or not all(v > 0 and v > max(clause_thresh) for v in clause_lifts):
            return False
    return found_heldout


def check_manifesto(path, pr_merged=None):
    target = Path(path)
    if not target.is_file():
        return {status: 0 for status in VALID_STATUSES}, [f"manifesto file not found: {target}"]
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {status: 0 for status in VALID_STATUSES}, [f"manifesto file unreadable: {target} ({exc})"]
    rows, errors = parse_manifesto(text)
    counts = {status: 0 for status in VALID_STATUSES}
    check_fn, cache = pr_merged or is_pr_merged, {}

    def cached_pr_merged(owner, repo, num):
        key = (owner.lower(), repo.lower(), num)
        if key not in cache:
            cache[key] = check_fn(owner, repo, num)
        return cache[key]

    for lineno, pid, _, status, ticket, evidence in rows:
        if status in counts:
            counts[status] += 1
        if status == "Shipped":
            missing = []
            if not has_shipped_pr(evidence, ticket, pr_merged=cached_pr_merged):
                missing.append("merged PR reference")
            if not has_proof_path(evidence):
                missing.append("proof path under evidence/")
            if missing:
                errors.append(f"line {lineno}: {pid} marked Shipped without {', '.join(missing)}")
            continue
        if status != "Proven":
            continue
        missing = []
        if not re.search(r"#844\b", evidence) or not has_valid_result_link(evidence):
            missing.append("#844 evidence link")
        if not lift_beats_noise(re.sub(r"#\d+\b", "", evidence)):
            missing.append("lift above numeric noise band")
        if JUDGE_NEG_RE.search(evidence) or not JUDGE_AFFIRM_RE.search(evidence):
            missing.append("affirmative judge validation note")
        if missing:
            errors.append(f"line {lineno}: {pid} marked Proven without {', '.join(missing)}")
    return counts, errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", default=str(DEFAULT_PATH), help="Path to harness-manifesto.md")
    counts, errors = check_manifesto(parser.parse_args(argv).path)
    summary = format_summary(counts)
    if errors:
        print(f"MANIFESTO_FAIL: {summary}\n" + "\n".join(f"  - {e}" for e in errors), file=sys.stderr)
        return 1
    print(f"MANIFESTO_OK: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
