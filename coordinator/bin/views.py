#!/usr/bin/env python3
"""Read views of shared state rebuilt from journal rows (board first; read-only)."""

import argparse, json, os, sys
from pathlib import Path

_BIN = Path(__file__).resolve().parent
if (_BIN / "journal.py").is_file() and str(_BIN) not in sys.path:
    sys.path.insert(0, str(_BIN))

import journal

BOARD_EVENTS = frozenset("alarm_raised alarm_withdrawn decision_shown decision_answered "
                         "decision_expired decision_cleared board_cli".split())
DEFAULT_BOARD = os.environ.get(
    "COORDINATOR_DECISIONS", str(Path.home() / "Code/coordinator/decisions.json"))


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _board(path):
    text = _text(path) or DEFAULT_BOARD
    return str(Path(text).expanduser())


def _upsert(items, key, item_id, board, **fields):
    cur = items.get(key) or {"id": item_id, "title": None, "kind": None, "board": board}
    cur["board"] = board
    for name, value in fields.items():
        if value is not None:
            cur[name] = value
    items[key] = cur


def board_view(rows):
    """Rebuild open board items (id, title, kind, board) from journal rows.

    Open state is keyed by (board, id): a withdraw on one board does not
    clear the same id on another. Title is filled only when a journal row
    carried one (decision_shown / board_cli). Unreadable board-event rows
    are counted and skipped. Returns {"items": [...], "unreadable": int}.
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
            board = _board(data.get("board"))
            key = (board, item_id)
            if event == "alarm_raised":
                _upsert(items, key, item_id, board, kind=_text(data.get("group")))
            else:
                items.pop(key, None)
            continue
        if event == "board_cli":
            item_id, verb = _text(data.get("id")), _text(data.get("verb"))
            card = data.get("card") if isinstance(data.get("card"), dict) else {}
            if item_id is None or verb is None:
                unreadable += 1; continue
            board = _board(DEFAULT_BOARD)
            key = (board, item_id)
            if verb == "raise":
                _upsert(items, key, item_id, board, title=_text(card.get("title")),
                        kind=_text(card.get("kind")) or _text(card.get("group")))
            elif verb == "remove":
                items.pop(key, None)
            elif verb == "patch":
                if key in items:
                    _upsert(items, key, item_id, board, title=_text(card.get("title")),
                            kind=_text(card.get("kind")) or _text(card.get("group")))
            else:
                unreadable += 1
            continue
        item_id = _text(row.get("item"))
        if item_id is None:
            unreadable += 1; continue
        board = _board(DEFAULT_BOARD)
        key = (board, item_id)
        if event == "decision_shown":
            _upsert(items, key, item_id, board, title=_text(data.get("title")),
                    kind=_text(row.get("kind")))
        else:
            items.pop(key, None)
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


def items_for_board(view_items, board_path):
    """View items whose board path is the selected decisions file."""
    target = _board(board_path)
    return [item for item in view_items if _board(item.get("board")) == target]


def diff_view(view_items, file_ids, board_path=None):
    scoped = items_for_board(view_items, board_path) if board_path is not None else view_items
    view_ids = {item["id"] for item in scoped}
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
    sys.stdout.write(format_diff(*diff_view(result["items"], file_ids, args.decisions)))
    if result["unreadable"]:
        print(f"unreadable_rows={result['unreadable']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
