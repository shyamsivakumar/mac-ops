#!/usr/bin/env python3
"""Standby watcher: cross-tab status and stated-merge proposals (SUM-3)."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

DEFAULT_STORE = Path.home() / ".local/state/coordinator/turn-summaries/standby"
MERGE_POS = re.compile(
    r"\b(?:i\s+(?:have\s+)?merged|squash[- ]merged|has\s+been\s+merged|have\s+been\s+merged|"
    r"changes\s+(?:are|were)\s+merged|merged\s+(?:the\s+changes|pr\s*#?\d+|#\d+|to\s+main))\b",
    re.IGNORECASE,
)
MERGE_NEG = re.compile(
    r"\b(?:not|never|haven't|hasn't|didn't|cannot|can't|won't|will\s+not|if|before|until|ready\s+to)\s+"
    r"(?:be\s+|been\s+)?merg",
    re.IGNORECASE,
)
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def has_merge_statement(reply: str) -> str | None:
    for raw in SENT_SPLIT.split(reply):
        sent = raw.strip()
        if not sent or MERGE_NEG.search(sent):
            continue
        if MERGE_POS.search(sent):
            return sent
    return None


def write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def load_tab(store: Path, tab: str) -> dict | None:
    path = store / f"{tab}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"standby_watcher: cannot read {path}: {exc}\n")
        sys.exit(1)


def read_arg_text(text: str | None, file_path: str | None, label: str) -> str:
    if file_path:
        try:
            return Path(file_path).read_text(encoding="utf-8")
        except OSError as exc:
            sys.stderr.write(f"standby_watcher: cannot read {file_path}: {exc}\n")
            sys.exit(1)
    if text is None:
        sys.stderr.write(f"standby_watcher: missing --{label} or --{label}-file\n")
        sys.exit(1)
    return text


def cmd_ingest(args: argparse.Namespace) -> int:
    user_text = read_arg_text(args.user, args.user_file, "user")
    reply_text = read_arg_text(args.reply, args.reply_file, "reply")
    record = {
        "tab": args.tab,
        "turn": str(args.turn),
        "user": user_text,
        "reply": reply_text,
        "summary": " ".join(reply_text.split()[:40]),
        "merged_sentence": has_merge_statement(reply_text),
        "ts": int(time.time()),
    }
    if not args.dry_run:
        write_atomic(Path(args.store) / f"{args.tab}.json", json.dumps(record, indent=2) + "\n")
    print(json.dumps({"tab": args.tab, "turn": str(args.turn), "merged": bool(record["merged_sentence"])}))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    store = Path(args.store)
    tabs = [t.strip() for t in args.tabs.split(",") if t.strip()]
    entries = {}
    for tab in tabs:
        rec = load_tab(store, tab)
        entries[tab] = (
            {"turn": rec["turn"], "summary": rec["summary"], "merged": bool(rec.get("merged_sentence"))}
            if rec else {"status": "no_ingested_turns"}
        )
    out = {"hc_reads": 0, "wall_ms": round((time.perf_counter() - t0) * 1000, 3), "tabs": entries}
    print(json.dumps(out, indent=2))
    return 0


def cmd_check_merge(args: argparse.Namespace) -> int:
    rec = load_tab(Path(args.store), args.after_tab)
    if rec is None:
        sys.stderr.write(f"standby_watcher: no ingested turn for {args.after_tab}\n")
        return 1
    sentence = has_merge_statement(rec.get("reply") or "")
    triggered = bool(sentence)
    proposed_text = (
        f"Tab {args.after_tab} stated it merged ({sentence}); start waiting tab {args.waiting_tab}."
        if triggered else None
    )
    proof = {
        "proposed_send_to": args.waiting_tab if triggered else None,
        "trigger": f"{args.after_tab}_merge_sentence" if triggered else None,
        "merge_polls": 0,
        "live_sends": 0,
        "proposed_text": proposed_text,
    }
    payload = json.dumps(proof, indent=2) + "\n"
    if args.proof_out and not args.dry_run:
        write_atomic(Path(args.proof_out), payload)
    print(payload.rstrip())
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Standby watcher for cross-tab status and stated merges (SUM-3).")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, flags in (
        ("ingest", (("--tab", True), ("--turn", "1"), ("--user", None), ("--user-file", None),
                    ("--reply", None), ("--reply-file", None), ("--store", str(DEFAULT_STORE)))),
        ("status", (("--tabs", True), ("--store", str(DEFAULT_STORE)))),
        ("check-merge", (("--after-tab", True), ("--waiting-tab", True),
                         ("--store", str(DEFAULT_STORE)), ("--proof-out", None))),
    ):
        sp = sub.add_parser(name)
        for flag, spec in flags:
            sp.add_argument(flag, required=spec is True, default=None if spec is True else spec)
        if name in ("ingest", "check-merge"):
            sp.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    return {"ingest": cmd_ingest, "status": cmd_status, "check-merge": cmd_check_merge}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
