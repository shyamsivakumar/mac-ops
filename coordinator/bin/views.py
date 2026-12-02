#!/usr/bin/env python3
"""Read views of shared state rebuilt from journal rows (board first; read-only)."""

import argparse, json, os, sys
from pathlib import Path

_BIN = Path(__file__).resolve().parent
if (_BIN / "journal.py").is_file() and str(_BIN) not in sys.path:
    sys.path.insert(0, str(_BIN))

import journal

BOARD_EVENTS = frozenset(
    "alarm_raised alarm_withdrawn decision_shown decision_answered "
    "decision_expired decision_cleared board_cli".split())
DEFAULT_BOARD = os.environ.get(
    "COORDINATOR_DECISIONS", str(Path.home() / "Code/coordinator/decisions.json"))


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _upsert(items, item_id, **fields):
    cur = items.get(item_id) or {"id": item_id, "title": None, "kind": None, "board": None}
    for key, value in fields.items():
        if value is not None:
            cur[key] = value
    items[item_id] = cur


def board_view(rows):
    """Rebuild open board items (id, title, kind, board) from journal rows.

    Unreadable board-event rows are counted and skipped. Returns
    {"items": [...], "unreadable": int}.
    """
    items, unreadable = {}, 0
    for row in rows:
        if not isinstance(row, dict):
            unreadable += 1; continue
        event = row.get("event")
        if not isinstance(event, str) or event not in BOARD_EVENTS:
            continue
        if "data" in row and not isinstance(row["data"], dict):
            unreadable += 1; continue
        data = row["data"] if isinstance(row.get("data"), dict) else {}
        if event in ("alarm_raised", "alarm_withdrawn"):
            item_id = _text(data.get("alarm"))
            if item_id is None:
                unreadable += 1; continue
            if event == "alarm_raised":
                _upsert(items, item_id, kind=_text(data.get("group")),
                        board=_text(data.get("board")) or DEFAULT_BOARD)
            else:
                items.pop(item_id, None)
            continue
        if event == "board_cli":
            item_id, verb = _text(data.get("id")), _text(data.get("verb"))
            card = data.get("card") if isinstance(data.get("card"), dict) else {}
            if item_id is None or verb is None:
                unreadable += 1; continue
            if verb == "raise":
                _upsert(items, item_id, title=_text(card.get("title")),
                        kind=_text(card.get("kind")) or _text(card.get("group")),
                        board=items.get(item_id, {}).get("board") or DEFAULT_BOARD)
            elif verb == "remove":
                items.pop(item_id, None)
            elif verb == "patch":
                if item_id in items:
                    _upsert(items, item_id, title=_text(card.get("title")),
                            kind=_text(card.get("kind")) or _text(card.get("group")))
            else:
                unreadable += 1
            continue
        item_id = _text(row.get("item"))
        if item_id is None:
            unreadable += 1; continue
        if event == "decision_shown":
            _upsert(items, item_id, title=_text(data.get("title")), kind=_text(row.get("kind")),
                    board=items.get(item_id, {}).get("board") or DEFAULT_BOARD)
        else:
            items.pop(item_id, None)
    return {"items": [items[k] for k in sorted(items)], "unreadable": unreadable}


def read_decisions(path=None):
    """Return the id set of decisions.json items, or None when unreadable."""
    try:
        board = json.loads(Path(path or DEFAULT_BOARD).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(board, dict) or not isinstance(board.get("items"), list):
        return None
    return {_text(e.get("id")) for e in board["items"]
            if isinstance(e, dict) and _text(e.get("id"))}


def diff_view(view_items, file_ids):
    view_ids = {item["id"] for item in view_items}
    return sorted(view_ids - file_ids), sorted(file_ids - view_ids)


def format_diff(view_only, file_only):
    lines = ["view not in decisions.json:"]
    lines += [f"  {i}" for i in view_only] or ["  (none)"]
    lines.append("decisions.json not in view:")
    lines += [f"  {i}" for i in file_only] or ["  (none)"]
    return "\n".join(lines) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(description="Journal read views of shared coordinator state.")
    p.add_argument("--diff", action="store_true",
                   help="print items in the journal view but not in decisions.json, and the reverse")
    p.add_argument("--decisions", default=DEFAULT_BOARD, help="path to decisions.json")
    args = p.parse_args(argv)
    if not args.diff:
        p.error("choose --diff")
    result = board_view(journal.recent_rows())
    file_ids = read_decisions(args.decisions)
    if file_ids is None:
        print(f"views: decisions board unreadable ({args.decisions})", file=sys.stderr)
        return 1
    sys.stdout.write(format_diff(*diff_view(result["items"], file_ids)))
    if result["unreadable"]:
        print(f"unreadable_rows={result['unreadable']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
