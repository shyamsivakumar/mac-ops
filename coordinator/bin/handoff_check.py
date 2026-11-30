#!/usr/bin/env python3
"""Fail-closed handoff check: reject unapproved instructions added to a send."""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import time
from pathlib import Path

ALLOWED_PREFIXES = (
    "From Coder (Shyam approved):",
    "From Coordinator (Shyam approved):",
    "From Harness (t1j):",
    "From Coordinator:",
)
EMPIRICAL_ALLOWED = {"be empirical", "prove it empirically", "be empirical: prove it empirically"}
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


def is_empirical_line(sentence: str) -> bool:
    return re.sub(r"\s+", " ", sentence.strip()).rstrip(".!?").lower() in EMPIRICAL_ALLOWED


def strip_prefix(text: str) -> str:
    stripped = text.lstrip()
    for prefix in ALLOWED_PREFIXES:
        if stripped.startswith(prefix):
            return stripped[len(prefix):].lstrip()
    return stripped


def sentences(text: str) -> list[str]:
    found: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line:
            found.extend(p.strip() for p in SENT_SPLIT.split(line) if p.strip())
    return found


def compare_handoff(approved: str, candidate: str) -> tuple[list[str], list[str]]:
    approved_body, cand_body = approved.strip(), strip_prefix(candidate).strip()
    approved_sents, cand_sents = sentences(approved_body), sentences(cand_body)
    allow_empirical = any(is_empirical_line(s) for s in approved_sents)
    added: list[str] = []
    missing: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, approved_sents, cand_sents).get_opcodes():
        if tag in ("delete", "replace"):
            missing.extend(approved_sents[i1:i2])
        if tag in ("insert", "replace"):
            for sent in cand_sents[j1:j2]:
                if sent and not (allow_empirical and is_empirical_line(sent)):
                    added.append(sent)
    if not added and not missing and approved_body != cand_body:
        kept = "\n".join(ln for ln in cand_body.splitlines() if not (allow_empirical and is_empirical_line(ln)))
        app_kept = "\n".join(ln for ln in approved_body.splitlines() if not (allow_empirical and is_empirical_line(ln)))
        if kept.strip() != app_kept.strip():
            added.append(cand_body)
    return added, missing


def read_text(path_str: str) -> str:
    try:
        return Path(path_str).read_text(encoding="utf-8")
    except OSError as exc:
        sys.stderr.write(f"handoff_check: cannot read {path_str}: {exc}\n")
        sys.exit(1)


def record_send(log_path: str, approved_ref: str, candidate: str, added: list[str], missing: list[str]) -> None:
    target = Path(log_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": int(time.time()), "approved": approved_ref, "candidate_words": len(candidate.split()),
        "added_instruction_sentences": len(added), "missing_approved_sentences": len(missing),
        "passed": not added and not missing,
    }
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")


def audit_field(item: dict, text_key: str, file_key: str, idx: int) -> str | None:
    val = read_text(str(item[file_key])) if file_key in item and item[file_key] else item.get(text_key)
    if not isinstance(val, str) or not val.strip():
        sys.stderr.write(f"handoff_check: audit record {idx} missing {text_key}/{file_key}\n")
        return None
    return val


def run_audit(audit_path: str) -> int:
    try:
        items = json.loads(read_text(audit_path))
    except ValueError as exc:
        sys.stderr.write(f"handoff_check: invalid JSON in {audit_path}: {exc}\n")
        return 1
    if not isinstance(items, list) or not items:
        sys.stderr.write(f"handoff_check: {audit_path} must be a non-empty JSON list\n")
        return 1
    total_added, total_missing = 0, 0
    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict):
            sys.stderr.write(f"handoff_check: audit record {idx} must be a JSON object\n")
            return 1
        approved = audit_field(item, "approved", "approved_file", idx)
        candidate = audit_field(item, "candidate", "candidate_file", idx)
        if approved is None or candidate is None:
            return 1
        label = str(item.get("id") or f"send-{idx}")
        added, missing = compare_handoff(approved, candidate)
        total_added += len(added)
        total_missing += len(missing)
        print(f"{label}: added_instruction_sentences={len(added)} missing_approved_sentences={len(missing)}")
    print(f"total_added_instruction_sentences={total_added} total_missing_approved_sentences={total_missing}")
    return 0 if total_added == 0 and total_missing == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed handoff check against approved ticket text.")
    parser.add_argument("--approved", help="Path to approved ticket or message file")
    parser.add_argument("--candidate", help="Path to candidate handoff text file")
    parser.add_argument("--audit", help="Path to JSON list of {id, approved, candidate} sends to audit")
    parser.add_argument("--record-log", help="Optional JSONL file to append send check records")
    parser.add_argument("--dry-run", action="store_true", help="Check only; write no files")
    args = parser.parse_args(argv)
    if args.audit:
        return run_audit(args.audit)
    if not args.approved or not args.candidate:
        sys.stderr.write("handoff_check: pass --approved and --candidate, or --audit\n")
        return 1
    approved, candidate = read_text(args.approved), read_text(args.candidate)
    added, missing = compare_handoff(approved, candidate)
    if args.record_log and not args.dry_run:
        record_send(args.record_log, args.approved, candidate, added, missing)
    print(f"added_instruction_sentences={len(added)}\nmissing_approved_sentences={len(missing)}")
    if added or missing:
        print("status=FAIL")
        for sent in added:
            print(f"added: {sent}")
        for sent in missing:
            print(f"missing: {sent}")
        return 1
    print("status=PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
