#!/usr/bin/env python3
"""Store short post-turn summaries beside full worker replies (SUM-1)."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

DEFAULT_STORE = Path.home() / ".local/state/coordinator/turn-summaries"
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
BULLET_RE = re.compile(r"^\s*(?:[-*]|\d+\.|#+)\s*")


def read_text(path_str: str) -> str:
    try:
        return Path(path_str).read_text(encoding="utf-8")
    except OSError as exc:
        sys.stderr.write(f"turn_summary: cannot read {path_str}: {exc}\n")
        sys.exit(1)


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip()).lower()


def extract_questions(text: str) -> list[str]:
    seen, out = set(), []
    for raw in text.splitlines():
        line = BULLET_RE.sub("", raw).strip()
        if "?" not in line:
            continue
        for part in SENT_SPLIT.split(line):
            part = part.strip()
            if part.endswith("?") and norm(part) not in seen:
                seen.add(norm(part))
                out.append(part)
    return out


def word_cap(full_words: int) -> int:
    return max(120, full_words // 4)


def build_summary(full_text: str) -> tuple[str, list[str], list[str]]:
    cap = word_cap(len(full_text.split()))
    questions = extract_questions(full_text)
    q_block = (["Open questions:"] + [f"- {q}" for q in questions]) if questions else []
    budget = max(0, cap - sum(len(x.split()) for x in q_block) - 2)
    points, used, seen = [], 0, set()
    for raw in full_text.splitlines():
        line = BULLET_RE.sub("", raw).strip()
        if not line or "?" in line or len(line.split()) < 3 or norm(line) in seen:
            continue
        seen.add(norm(line))
        words = line.split()
        if used + len(words) + 1 > budget:
            rem = budget - used - 1
            if rem >= 6 and not points:
                points.append(" ".join(words[:rem]) + "...")
            break
        points.append(line)
        used += len(words) + 1
    lines = (["Key points:"] + [f"- {p}" for p in points] if points else []) + q_block
    if not lines:
        lines = [" ".join(full_text.split()[:min(cap, 40)]) or "(empty turn)"]
    return "\n".join(lines) + "\n", points, questions


def write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def cmd_summarize(args: argparse.Namespace) -> int:
    full_text = read_text(args.full)
    summary_text, points, questions = build_summary(full_text)
    record = {
        "tab": args.tab, "turn": str(args.turn), "full_path": str(Path(args.full).resolve()),
        "full_words": len(full_text.split()), "summary_words": len(summary_text.split()),
        "questions_in_full": len(questions), "questions_in_summary": len(extract_questions(summary_text)),
        "key_points": points, "open_questions": questions, "summary_text": summary_text, "ts": int(time.time()),
    }
    if not args.dry_run:
        tab_dir = Path(args.store) / args.tab
        payload = json.dumps(record, indent=2) + "\n"
        write_atomic(tab_dir / f"{args.turn}.json", payload)
        write_atomic(tab_dir / "latest.json", payload)
        if args.summary_out:
            write_atomic(Path(args.summary_out), summary_text)
    keys = ("tab", "turn", "full_words", "summary_words", "questions_in_full", "questions_in_summary")
    print(json.dumps({k: record[k] for k in keys}))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    full_text, summary_text = read_text(args.full), read_text(args.summary)
    fw, sw = len(full_text.split()), len(summary_text.split())
    cap = word_cap(fw)
    q_full, q_sum = extract_questions(full_text), extract_questions(summary_text)
    sum_norm = {norm(q) for q in q_sum}
    missing = [q for q in q_full if norm(q) not in sum_norm]
    ok = sw <= cap and not missing and len(q_sum) == len(q_full)
    for k, v in (("full_words", fw), ("summary_words", sw), ("cap_words", cap),
                 ("questions_in_full", len(q_full)), ("questions_in_summary", len(q_sum)),
                 ("missing_questions", len(missing)), ("status", "PASS" if ok else "FAIL")):
        print(f"{k}={v}")
    return 0 if ok else 1


def cmd_report(args: argparse.Namespace) -> int:
    latest = Path(args.store) / args.tab / "latest.json"
    try:
        record = json.loads(latest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"turn_summary: cannot load summary for {args.tab}: {exc}\n")
        return 1
    print(record["summary_text"].rstrip())
    print(f"Full transcript: hc read --lines 200 {args.tab} ({record['full_words']} words; ref: {record['full_path']})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Post-turn summary store and checker (SUM-1).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_sum = sub.add_parser("summarize")
    p_sum.add_argument("--tab", required=True); p_sum.add_argument("--full", required=True)
    p_sum.add_argument("--turn", default="latest"); p_sum.add_argument("--store", default=str(DEFAULT_STORE))
    p_sum.add_argument("--summary-out"); p_sum.add_argument("--dry-run", action="store_true")
    p_chk = sub.add_parser("check")
    p_chk.add_argument("--full", required=True); p_chk.add_argument("--summary", required=True)
    p_rep = sub.add_parser("report")
    p_rep.add_argument("--tab", required=True); p_rep.add_argument("--store", default=str(DEFAULT_STORE))
    args = parser.parse_args(argv)
    return {"summarize": cmd_summarize, "check": cmd_check, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
