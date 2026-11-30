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
    r"(?:the\s+(?:changes|pr|branch|fix|patch)|pr\s*#?\d+|#\d+)(?:\s+(?:to|into)\s+main)?|"
    r"(?:the\s+)?(?:changes|pr(?:\s*#?\d+)?|branch)\s+(?:has\s+been|have\s+been|is|are|was|were)\s+"
    r"(?:squash[- ]?)?merged(?:\s+(?:to|into)\s+main)?)[.!]*$", re.IGNORECASE)
REPLY_NEG = re.compile(
    r"\b(?:remains?\s+open|still\s+open|not\s+(?:yet\s+)?merged|never\s+merged|unmerged|reverted|rolled\s+back|"
    r"dry[- ]run|locally\s+only|test\s+only|example|expected\s+reply|sample|template|wrote|said|replied|quoted|claimed)\b", re.IGNORECASE)
SENT_SPLIT, TAB_RE = re.compile(r"(?<=[.!?])\s+|\n+"), re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def die(msg: str) -> None:
    raise SystemExit(f"standby_watcher: {msg}")


def valid_tab(tab: str) -> str:
    if not TAB_RE.match(tab):
        die(f"invalid tab name {tab!r}")
    return tab


def has_merge_statement(reply: str) -> str | None:
    if REPLY_NEG.search(reply):
        return None
    fence, in_quote, skip_para, para, paras = None, False, False, [], []

    def flush() -> None:
        nonlocal skip_para
        if para:
            if not skip_para:
                paras.append(" ".join(para))
            skip_para, para[:] = False, []

    for line in reply.splitlines():
        if fence:
            fence = None if re.match(rf"^\s*{re.escape(fence[0])}{{{fence[1]},}}\s*$", line) else fence
        elif m := re.match(r"^\s*(`{3,}|~{3,})", line):
            flush()
            fence, in_quote = (m.group(1)[0], len(m.group(1))), False
        elif not line.strip():
            flush()
            in_quote = False
        elif in_quote or re.match(r"^\s*>", line):
            flush()
            in_quote, skip_para = True, line.rstrip().endswith(":")
        elif not para and re.match(r"^(?: {4}|\t)", line):
            flush()
        elif line.rstrip().endswith(":"):
            para.extend([re.sub(r"^\s*[-*]\s+", "", line.strip())] if para else [])
            flush()
            skip_para = True
        else:
            if re.match(r"^\s*[-*]\s+", line):
                flush()
            para.append(re.sub(r"^\s*[-*]\s+", "", line.strip()))
    flush()
    return next((s for text in paras for raw in SENT_SPLIT.split(text) if (s := raw.strip()) and MERGE_POS.match(s)), None)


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
        die(f"cannot read {path}: {exc}")


def read_arg_text(text: str | None, file_path: str | None, label: str) -> str:
    if not file_path:
        return text if text is not None else die(f"missing --{label} or --{label}-file")
    try:
        return Path(file_path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        die(f"cannot read {file_path}: {exc}")


def cmd_ingest(args: argparse.Namespace) -> int:
    tab, user, reply = valid_tab(args.tab), read_arg_text(args.user, args.user_file, "user"), read_arg_text(args.reply, args.reply_file, "reply")
    rec = {"tab": tab, "turn": str(args.turn), "user": user, "reply": reply, "summary": " ".join(reply.split()[:40]), "merged_sentence": has_merge_statement(reply), "ts": int(time.time())}
    if not args.dry_run:
        write_atomic(Path(args.store) / f"{tab}.json", json.dumps(rec, indent=2) + "\n")
    print(json.dumps({"tab": tab, "turn": str(args.turn), "merged": bool(rec["merged_sentence"])}))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    t0, store, tabs = time.perf_counter(), Path(args.store), [valid_tab(t.strip()) for t in args.tabs.split(",") if t.strip()]
    if not tabs:
        die("--tabs must name at least one tab")
    entries = {t: ({"turn": r.get("turn"), "summary": r.get("summary", ""), "merged": bool(r.get("merged_sentence"))} if (r := load_tab(store, t)) else {"status": "no_ingested_turns"}) for t in tabs}
    print(json.dumps({"hc_reads": 0, "wall_ms": round((time.perf_counter() - t0) * 1000, 3), "tabs": entries}, indent=2))
    return 0


def cmd_check_merge(args: argparse.Namespace) -> int:
    after, waiting, store = valid_tab(args.after_tab), valid_tab(args.waiting_tab), Path(args.store)
    pout, sroot = Path(args.proof_out) if args.proof_out else None, store.resolve()
    if pout and any(p == sroot or (sys.platform == "darwin" and str(p).lower() == str(sroot).lower()) or (sroot.exists() and p.exists() and p.samefile(sroot)) for base in (pout.resolve(), pout.parent.resolve()) for p in (base, *base.parents)):
        die("--proof-out collides with tab store directory")
    if (rec := load_tab(store, after)) is None:
        die(f"no ingested turn for {after}")
    s = has_merge_statement(rec.get("reply") or "")
    payload = json.dumps({"proposed_send_to": waiting if s else None, "trigger": f"{after}_merge_sentence" if s else None, "merge_polls": 0, "live_sends": 0, "proposed_text": f"Tab {after} stated it merged ({s}); start waiting tab {waiting}." if s else None}, indent=2) + "\n"
    if args.proof_out and not args.dry_run:
        write_atomic(Path(args.proof_out), payload)
    print(payload.rstrip())
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Standby watcher for cross-tab status and stated merges (SUM-3).")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, flags in (
        ("ingest", (("--tab", True), ("--turn", "1"), ("--user", None), ("--user-file", None), ("--reply", None), ("--reply-file", None), ("--store", str(DEFAULT_STORE)), ("--dry-run", False))),
        ("status", (("--tabs", True), ("--store", str(DEFAULT_STORE)))),
        ("check-merge", (("--after-tab", True), ("--waiting-tab", True), ("--store", str(DEFAULT_STORE)), ("--proof-out", None), ("--dry-run", False))),
    ):
        sp = sub.add_parser(name)
        for flag, spec in flags:
            sp.add_argument(flag, action="store_true") if spec is False else sp.add_argument(flag, required=spec is True, default=None if spec is True else spec)
    return {"ingest": cmd_ingest, "status": cmd_status, "check-merge": cmd_check_merge}[(ns := p.parse_args(argv)).cmd](ns)


if __name__ == "__main__":
    sys.exit(main())
