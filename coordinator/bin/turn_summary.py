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
URL_RE = re.compile(r"https?://[^\s)\]>\"']+?(?=[?.!,:;)\]>\"']*(?:\s|$))")
Q_SENT_SPLIT = re.compile(r"(?<=[.!])\s+|(?<=\?)\s+(?![(\[\"'—–-])")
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
        if "?" in URL_RE.sub("", line):
            for part in (p.strip() for p in Q_SENT_SPLIT.split(line)):
                if "?" in URL_RE.sub("", part) and norm(part) not in seen:
                    seen.add(norm(part))
                    out.append(part)
    return out


def build_summary(full_text: str) -> tuple[str, list[str], list[str]]:
    cap, questions = max(120, len(full_text.split()) // 4), extract_questions(full_text)
    q_block = (["Open questions:"] + [f"- {q}" for q in questions]) if questions else []
    budget, points, used, seen = max(0, cap - sum(len(x.split()) for x in q_block) - 2), [], 0, set()
    for raw in full_text.splitlines():
        words = (line := BULLET_RE.sub("", raw).strip()).split()
        if not line or "?" in URL_RE.sub("", line) or len(words) < 3 or norm(line) in seen:
            continue
        seen.add(norm(line))
        if used + len(words) + 1 > budget:
            if budget - used - 1 >= 6 and not points:
                points.append(" ".join(words[:budget - used - 1]) + "...")
            break
        points.append(line)
        used += len(words) + 1
    lines = ((["Key points:"] + [f"- {p}" for p in points] if points else []) + q_block) or [" ".join(full_text.split()[:min(cap, 40)]) or "(empty turn)"]
    return "\n".join(lines) + "\n", points, questions


def safe_id(val: str, label: str) -> str:
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", val):
        sys.stderr.write(f"turn_summary: invalid {label} {val!r}\n")
        sys.exit(1)
    return val


def write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def collides(a: Path, b: Path) -> bool:
    try:
        return a == b or (sys.platform == "darwin" and str(a).lower() == str(b).lower()) or a.samefile(b)
    except OSError:
        return False


def cmd_summarize(args: argparse.Namespace) -> int:
    tab, turn = safe_id(args.tab, "tab"), safe_id(str(args.turn), "turn")
    full_path, tab_dir = Path(args.full).resolve(), (Path(args.store) / tab).resolve()
    turn_path, latest_path = (tab_dir / f"{turn}.json").resolve(), (tab_dir / "latest.json").resolve()
    out_path = Path(args.summary_out).resolve() if args.summary_out else None
    pairs = [(p, full_path) for p in (turn_path, latest_path, out_path) if p] + ([(out_path, turn_path), (out_path, latest_path)] if out_path else [])
    if any(collides(a, b) for a, b in pairs):
        sys.stderr.write("turn_summary: output path collides with --full or store record\n")
        return 1
    full_text = read_text(args.full)
    summary_text, points, questions = build_summary(full_text)
    record = {
        "tab": tab, "turn": turn, "full_path": str(full_path), "full_words": len(full_text.split()),
        "summary_words": len(summary_text.split()), "questions_in_full": len(questions),
        "questions_in_summary": len(extract_questions(summary_text)), "key_points": points,
        "open_questions": questions, "summary_text": summary_text, "ts": int(time.time()),
    }
    if not args.dry_run:
        write_atomic(turn_path, json.dumps(record, indent=2) + "\n")
        write_atomic(latest_path, json.dumps(record, indent=2) + "\n")
        if out_path:
            write_atomic(out_path, summary_text)
    print(json.dumps({k: record[k] for k in ("tab", "turn", "full_words", "summary_words", "questions_in_full", "questions_in_summary")}))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    full_text, summary_text = read_text(args.full), read_text(args.summary)
    fw, sw = len(full_text.split()), len(summary_text.split())
    cap, q_full, q_sum = max(120, fw // 4), extract_questions(full_text), extract_questions(summary_text)
    missing = [q for q in q_full if norm(q) not in {norm(x) for x in q_sum}]
    ok = sw <= cap and not missing and len(q_sum) == len(q_full)
    print(f"full_words={fw}\nsummary_words={sw}\ncap_words={cap}\nquestions_in_full={len(q_full)}\n"
          f"questions_in_summary={len(q_sum)}\nmissing_questions={len(missing)}\nstatus={'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


def cmd_report(args: argparse.Namespace) -> int:
    tab = safe_id(args.tab, "tab")
    try:
        record = json.loads((Path(args.store) / tab / "latest.json").read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError("expected JSON object")
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"turn_summary: cannot load summary for {tab}: {exc}\n")
        return 1
    print(f"{record['summary_text'].rstrip()}\nFull transcript: hc read --lines 200 {tab} ({record['full_words']} words; ref: {record['full_path']})")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Post-turn summary store and checker (SUM-1).")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, flags in (
        ("summarize", (("--tab", True), ("--full", True), ("--turn", "latest"),
                       ("--store", str(DEFAULT_STORE)), ("--summary-out", None), ("--dry-run", False))),
        ("check", (("--full", True), ("--summary", True))),
        ("report", (("--tab", True), ("--store", str(DEFAULT_STORE)))),
    ):
        sp = sub.add_parser(name)
        for flag, spec in flags:
            sp.add_argument(flag, action="store_true") if spec is False else sp.add_argument(flag, required=spec is True, default=None if spec is True else spec)
    args = p.parse_args(argv)
    return {"summarize": cmd_summarize, "check": cmd_check, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
