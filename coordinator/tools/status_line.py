#!/usr/bin/env python3
"""Print one v2 factory status line from the journal, blocked file, and decisions."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
import time
from typing import Any

_MERGED_EVS = frozenset(("merged", "merged_outside_lane", "partial_merged"))
_GATE_OPEN_EVS = frozenset(("gate_queued", "gate", "prereview_queued", "pr_opened", "pr_head"))
_ATT_START_EVS = frozenset(("attempt_started", "launched", "ticket_started"))
_ATT_END_EVS = frozenset(("attempt_ended", "job_ended", "thread_ended", "launch_failed", "run_reaped", "dropped"))
_DEC_CLOSE_EVS = frozenset(("decision", "decision_answered", "decision_cleared", "decision_expired"))
_DONE_CARD_STATUS = frozenset(("answered", "cleared", "resolved", "closed", "done", "expired"))


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        out = float(val)
    except OverflowError:
        return None
    return out if math.isfinite(out) else None


def _parse_ts(val: Any) -> float | None:
    if (num := _finite(val)) is not None:
        return num
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_blocked_file(blocked_path: Path, now: float) -> tuple[set[str], set[str]]:
    raw = _load_json(blocked_path)
    if not isinstance(raw, dict):
        return set(), set()
    entries = raw.get("blocked") if isinstance(raw.get("blocked"), dict) else raw
    active, cleared = set(), set()
    for key, info in entries.items():
        if not isinstance(key, str) or not key:
            continue
        exp = _finite(info.get("expires_at")) if isinstance(info, dict) else _finite(info)
        if exp is not None and exp > now:
            active.add(key)
        else:
            cleared.add(key)
    return active, cleared


def _oldest_card(decisions_path: Path, raised_ts: dict[str, float], now: float) -> dict[str, Any] | None:
    raw = _load_json(decisions_path)
    cards: list[dict[str, Any]] = []
    fallback_ts: float | None = None
    if isinstance(raw, dict):
        fallback_ts = _parse_ts(raw.get("updated"))
        items = raw.get("items") or raw.get("cards") or ()
        if isinstance(items, dict):
            cards = [{**v, "id": str(v.get("id") or k)} for k, v in items.items() if isinstance(v, dict)]
        elif isinstance(items, list):
            cards = [c for c in items if isinstance(c, dict)]
    elif isinstance(raw, list):
        cards = [c for c in raw if isinstance(c, dict)]

    candidates: list[tuple[float, str]] = []
    if cards:
        for card in cards:
            cid = str(card.get("id") or "").strip()
            status = str(card.get("status") or "").strip().lower()
            if not cid or status in _DONE_CARD_STATUS or card.get("answered") is True or card.get("answer"):
                continue
            ts = next((t for k in ("created_at", "createdAt", "ts", "updated_at", "updatedAt") if (t := _parse_ts(card.get(k))) is not None), None)
            if ts is None:
                ts = raised_ts.get(cid, fallback_ts)
            if ts is not None:
                candidates.append((ts, cid))
    elif raw is None:
        candidates = [(ts, cid) for cid, ts in raised_ts.items()]

    if not candidates:
        return None
    oldest_ts, oldest_id = min(candidates, key=lambda item: (item[0], item[1]))
    return {"id": oldest_id, "age_minutes": max(0, int((now - oldest_ts) // 60))}


def summarize(
    journal_dir: str | Path,
    blocked_file: str | Path,
    decisions_file: str | Path | None = None,
    *,
    now: float | None = None,
    hours: float = 24.0,
    stall_minutes: float = 120.0,
) -> dict[str, Any]:
    eff_now = time.time() if now is None else float(now)
    cutoff = eff_now - hours * 3600.0
    stall_sec = stall_minutes * 60.0
    jdir = Path(journal_dir).expanduser()

    merges = unreadable = 0
    gate_prs: set[tuple[str, int]] = set()
    cap_prs: set[tuple[str, int]] = set()
    active_atts: dict[str, float] = {}
    blocked: dict[str, float] = {}
    raised_decisions: dict[str, float] = {}

    if jdir.is_dir():
        for path in sorted(jdir.glob("events-*.jsonl")):
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    unreadable += 1
                    continue
                if not isinstance(row, dict) or not isinstance(row.get("event"), str):
                    unreadable += 1
                    continue
                ev = row["event"]
                data = row.get("data") if isinstance(row.get("data"), dict) else {}
                ts = _parse_ts(row.get("ts"))
                in_window = ts is not None and cutoff <= ts <= eff_now
                repo = row.get("repo") if isinstance(row.get("repo"), str) else ""
                pr = row.get("pr") if isinstance(row.get("pr"), int) and not isinstance(row.get("pr"), bool) else None
                pr_key = (repo, pr) if repo and pr is not None else None
                att = row.get("attempt") if isinstance(row.get("attempt"), str) and row.get("attempt") else None

                if ev in _MERGED_EVS:
                    if in_window:
                        merges += 1
                    if pr_key:
                        gate_prs.discard(pr_key)
                        cap_prs.discard(pr_key)
                elif ev in _GATE_OPEN_EVS and pr_key and in_window:
                    gate_prs.add(pr_key)
                elif ev == "gate_verdict" and pr_key:
                    verdict = str(data.get("verdict") or "").strip().upper()
                    if verdict == "PASS":
                        gate_prs.discard(pr_key)
                    elif verdict == "FAIL" and in_window:
                        gate_prs.add(pr_key)
                elif ev == "pr_closed" and pr_key:
                    gate_prs.discard(pr_key)
                    cap_prs.discard(pr_key)
                elif ev == "round_cap" and pr_key:
                    cap_prs.add(pr_key)
                elif ev in ("round_cap_extended", "gate_cap_waived") and pr_key:
                    cap_prs.discard(pr_key)

                if ev in _ATT_START_EVS and att and ts is not None:
                    active_atts.setdefault(att, ts)
                elif ev in _ATT_END_EVS and att:
                    active_atts.pop(att, None)

                prov = data.get("provider") if isinstance(data.get("provider"), str) else ""
                if ev == "provider_blocked" and prov:
                    exp = _finite(data.get("expires_at"))
                    if exp is not None:
                        blocked[prov] = exp
                elif ev == "provider_unblocked" and prov:
                    blocked.pop(prov, None)

                subj = data.get("subject") if isinstance(data.get("subject"), str) else (row.get("item") if isinstance(row.get("item"), str) else "")
                if ev in ("decision_raised", "decision_shown") and subj and ts is not None:
                    raised_decisions.setdefault(subj, ts)
                elif ev in _DEC_CLOSE_EVS and subj:
                    raised_decisions.pop(subj, None)

    stalled = sum(1 for started in active_atts.values() if eff_now - started >= stall_sec)
    file_active, file_cleared = _read_blocked_file(Path(blocked_file).expanduser(), eff_now)
    live_blocked = ({p for p, exp in blocked.items() if exp > eff_now} - file_cleared) | file_active
    dec_path = Path(decisions_file).expanduser() if decisions_file else Path(os.environ.get("COORDINATOR_DECISIONS") or "~/Code/coordinator/decisions.json").expanduser()
    return {
        "merges": merges,
        "open_prs_at_gate": len(gate_prs),
        "round_cap_prs": len(cap_prs),
        "stalled_attempts": stalled,
        "blocked_providers": len(live_blocked),
        "unreadable_lines": unreadable,
        "oldest_waiting_on_shyam": _oldest_card(dec_path, raised_decisions, eff_now),
    }


def format_line(snap: dict[str, Any]) -> str:
    oldest = snap.get("oldest_waiting_on_shyam")
    if isinstance(oldest, dict) and oldest.get("id"):
        mins = int(oldest.get("age_minutes") or 0)
        h, r = divmod(mins, 60)
        age = f"{r}m" if not h else (f"{h}h{r}m" if r else f"{h}h")
        wait = f"{oldest['id']}({age})"
    else:
        wait = "none"
    return (
        f"merges={snap['merges']} gate={snap['open_prs_at_gate']} round_cap={snap['round_cap_prs']} "
        f"stalled={snap['stalled_attempts']} blocked={snap['blocked_providers']} "
        f"waiting_shyam={wait} unreadable={snap['unreadable_lines']}"
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="One-line v2 factory status from journal, blocked file, and decisions.")
    p.add_argument("--json", action="store_true", dest="as_json")
    p.add_argument("--journal-dir", default=os.environ.get("COORD_JOURNAL_DIR") or "~/.local/state/coordinator/journal")
    p.add_argument("--blocked-file", default=os.path.join(os.environ.get("COORDQ_DIR", "~/Code/coordinator/queue"), "providers-blocked.json"))
    p.add_argument("--decisions-file", default=os.environ.get("COORDINATOR_DECISIONS") or "~/Code/coordinator/decisions.json")
    p.add_argument("--hours", type=float, default=24.0)
    p.add_argument("--stall-minutes", type=float, default=120.0)
    p.add_argument("--now", type=float, default=None)
    a = p.parse_args(argv)
    if _finite(a.hours) is None or a.hours <= 0 or _finite(a.stall_minutes) is None or a.stall_minutes < 0 or (a.now is not None and _finite(a.now) is None):
        print("status_line: invalid numeric option", file=sys.stderr)
        return 2
    snap = summarize(a.journal_dir, a.blocked_file, a.decisions_file, now=a.now, hours=a.hours, stall_minutes=a.stall_minutes)
    print(json.dumps(snap, sort_keys=True) if a.as_json else format_line(snap))
    return 0


if __name__ == "__main__":
    sys.exit(main())
