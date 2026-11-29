#!/usr/bin/env python3
"""Check the HQFlow map offline: every referenced file exists inside the root, line
bounds fit the file, and every named symbol still exists in that file.

Reads `.codehq/repository-map.json`, each indexed workflow's entry point, and the
workflow's step `sources` and `tests`. Exit 1 with `DRIFT` lines on any bad reference.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

WORKFLOW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def python_symbols(path: Path, text: str) -> "set[str] | None":
    first = text.split("\n", 1)[0]
    if not (path.suffix == ".py" or (first.startswith("#!") and "python" in first)):
        return None
    symbols: set[str] = set()
    for node in ast.parse(text, filename=str(path)).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.add(node.name)
            for item in getattr(node, "body", []):
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols.update((item.name, f"{node.name}.{item.name}"))
    return symbols


def check_ref(root: Path, where: str, ref: dict[str, object], drift: list[str]) -> None:
    name = ref.get("file")
    if not isinstance(name, str) or not name:
        drift.append(f"DRIFT {where}: reference without a file")
        return
    path = root / name
    try:
        resolved = path.resolve()
        inside = resolved.is_relative_to(root) and not path.is_symlink()
    except (OSError, RuntimeError, ValueError):
        inside = False
    if not inside:
        drift.append(f"DRIFT {where} {name}: path escapes the checkout")
        return
    if not resolved.is_file():
        drift.append(f"DRIFT {where} {name}: file not found")
        return
    text = resolved.read_text(errors="replace")
    lines = text.count("\n") + (0 if text.endswith("\n") else 1)
    start, end = ref.get("line"), ref.get("endLine")
    if (start is not None and (type(start) is not int or start < 1 or start > lines)) or \
       (end is not None and (type(end) is not int or start is None or end < start or end > lines)):
        drift.append(f"DRIFT {where} {name}: line {start}..{end} outside 1..{lines}")
        return
    symbol = ref.get("symbol")
    if symbol is not None and not isinstance(symbol, str):
        drift.append(f"DRIFT {where} {name}: symbol must be text")
    elif symbol:
        found = python_symbols(resolved, text)
        if found is None and not re.search(rf"(?m)^\s*(?:export\s+)?(?:async\s+)?(?:function|class|def)\s+{re.escape(symbol)}\b|"
                                           rf"(?m)^\s*(?:export\s+)?(?:const|let|var)\s+{re.escape(symbol)}\b", text):
            found = set()
        if found is not None and symbol not in found:
            drift.append(f"DRIFT {where} {name}:{symbol}: symbol not found")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1],
                        help="checkout to check (default: the one this script lives in)")
    root = parser.parse_args(argv).root.expanduser().resolve()
    try:
        index = json.loads((root / ".codehq/repository-map.json").read_text())
        entries = index["workflows"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"DRIFT .codehq/repository-map.json: unreadable ({exc.__class__.__name__})", file=sys.stderr)
        return 1
    drift: list[str] = []
    if not isinstance(entries, list):
        entries = []
    for entry in entries:
        wid = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(wid, str) or not WORKFLOW_ID.fullmatch(wid):
            drift.append(f"DRIFT .codehq/repository-map.json: workflow id {wid!r} is not a safe file name")
            continue
        where = f".codehq/workflows/{wid}.json"
        try:
            workflow = json.loads((root / where).read_text())
        except (OSError, ValueError) as exc:
            drift.append(f"DRIFT {where}: unreadable ({exc.__class__.__name__})")
            continue
        if workflow.get("id") != wid:
            drift.append(f"DRIFT {where}: id {workflow.get('id')!r} differs from the index")
        check_ref(root, f"{where} index entryPoint", entry.get("entryPoint") or {}, drift)
        check_ref(root, f"{where} entryPoint", workflow.get("entryPoint") or {}, drift)
        for step in workflow.get("steps") or []:
            sid = step.get("id") if isinstance(step, dict) else "?"
            for kind in ("sources", "tests"):
                refs = step.get(kind) if isinstance(step, dict) else None
                if not isinstance(refs, list):
                    continue
                for ref in refs:
                    check_ref(root, f"{where} step {sid} {kind}", ref if isinstance(ref, dict) else {}, drift)
    if drift:
        print("\n".join(drift), file=sys.stderr)
        return 1
    print(f"HQFLOW_CHECK_OK {len(entries)} workflow(s) indexed, all references resolve")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
