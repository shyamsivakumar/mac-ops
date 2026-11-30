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
    r"^(?:(?:(?:i|we)\s+(?:have\s+)?|(?:i've|we've)\s+)?(?:squash[- ]?)?merged\s+"
    r"(?:the\s+(?:changes|pr|branch|fix|patch)|pr\s*#?\d+|#\d+|it|this|that|to\s+main|into\s+main)|"
    r"(?:the\s+)?(?:changes|pr(?:\s*#?\d+)?|branch)\s+(?:has\s+been|have\s+been|is|are|was|were)\s+(?:squash[- ]?)?merged)\b", re.IGNORECASE)
MERGE_NEG = re.compile(
    r"\b(?:no|not|never|nobody|nothing|none|neither|nor|zero|0|unmerged|but|except|instead|fail\w*|refus\w*|block\w*|"
    r"haven't|hasn't|didn't|don't|isn't|aren't|wasn't|weren't|cannot|can't|won't|wouldn't|shouldn't|couldn't|"
    r"if|unless|before|until|once|when|whether|would|should|could|might|may|will|ready\s+to|wait\w*|pending)\b", re.IGNORECASE)
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
TAB_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def valid_tab(tab: str) -> str:
    if not TAB_RE.match(tab):
        sys.stderr.write(f"standby_watcher: invalid tab name {tab!r}\n")
        sys.exit(1)
    return tab


def has_merge_statement(reply: str) -> str | None:
    for sent in (re.sub(r"^\s*[-*]\s*", "", raw.strip()) for raw in SENT_SPLIT.split(reply)):
        if sent and "?" not in sent and '"' not in sent and not MERGE_NEG.search(sent) and MERGE_POS.search(sent):
            return sent
    return None


def write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def load_tab(store: Path, tab: str) -> dict | None:
    path = store / f"{valid_tab(tab)}.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("reply"), str):
            raise ValueError("expected JSON object with string reply")
        return data
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"standby_watcher: cannot read {path}: {exc}\n")
        sys.exit(1)


def read_arg_text(text: str | None, file_path: str | None, label: str) -> str:
    if file_path:
        try:
            return Path(file_path).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            sys.stderr.write(f"standby_watcher: cannot read {file_path}: {exc}\n")
            sys.exit(1)
    if text is None:
        sys.stderr.write(f"standby_watcher: missing --{label} or --{label}-file\n")
        sys.exit(1)
    return text


def cmd_ingest(args: argparse.Namespace) -> int:
    tab = valid_tab(args.tab)
    user_text = read_arg_text(args.user, args.user_file, "user")
    reply_text = read_arg_text(args.reply, args.reply_file, "reply")
    record = {
        "tab": tab, "turn": str(args.turn), "user": user_text, "reply": reply_text,
        "summary": " ".join(reply_text.split()[:40]),
        "merged_sentence": has_merge_statement(reply_text), "ts": int(time.time()),
    }
    if not args.dry_run:
        write_atomic(Path(args.store) / f"{tab}.json", json.dumps(record, indent=2) + "\n")
    print(json.dumps({"tab": tab, "turn": str(args.turn), "merged": bool(record["merged_sentence"])}))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    t0, store = time.perf_counter(), Path(args.store)
    tabs = [valid_tab(t.strip()) for t in args.tabs.split(",") if t.strip()]
    if not tabs:
        sys.stderr.write("standby_watcher: --tabs must name at least one tab\n")
        return 1
    entries = {}
    for tab in tabs:
        rec = load_tab(store, tab)
        entries[tab] = (
            {"turn": rec.get("turn"), "summary": rec.get("summary", ""), "merged": bool(rec.get("merged_sentence"))}
            if rec else {"status": "no_ingested_turns"}
        )
    print(json.dumps({"hc_reads": 0, "wall_ms": round((time.perf_counter() - t0) * 1000, 3), "tabs": entries}, indent=2))
    return 0


def cmd_check_merge(args: argparse.Namespace) -> int:
    after, waiting, store = valid_tab(args.after_tab), valid_tab(args.waiting_tab), Path(args.store)
    pout = Path(args.proof_out).resolve() if args.proof_out else None
    if pout and any(pout == (s := (store / f"{t}.json").resolve()) or (sys.platform == "darwin" and str(pout).lower() == str(s).lower()) or (s.exists() and pout.exists() and pout.samefile(s)) for t in (after, waiting)):
        sys.stderr.write("standby_watcher: --proof-out collides with tab store record\n")
        return 1
    rec = load_tab(store, after)
    if rec is None:
        sys.stderr.write(f"standby_watcher: no ingested turn for {after}\n")
        return 1
    sentence = has_merge_statement(rec.get("reply") or "")
    proof = {
        "proposed_send_to": waiting if sentence else None,
        "trigger": f"{after}_merge_sentence" if sentence else None,
        "merge_polls": 0, "live_sends": 0,
        "proposed_text": f"Tab {after} stated it merged ({sentence}); start waiting tab {waiting}." if sentence else None,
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
                    ("--reply", None), ("--reply-file", None), ("--store", str(DEFAULT_STORE)), ("--dry-run", False))),
        ("status", (("--tabs", True), ("--store", str(DEFAULT_STORE)))),
        ("check-merge", (("--after-tab", True), ("--waiting-tab", True),
                         ("--store", str(DEFAULT_STORE)), ("--proof-out", None), ("--dry-run", False))),
    ):
        sp = sub.add_parser(name)
        for flag, spec in flags:
            sp.add_argument(flag, action="store_true") if spec is False else sp.add_argument(flag, required=spec is True, default=None if spec is True else spec)
    return {"ingest": cmd_ingest, "status": cmd_status, "check-merge": cmd_check_merge}[p.parse_args(argv).cmd](p.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
