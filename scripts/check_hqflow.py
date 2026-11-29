#!/usr/bin/env python3
"""Validate HQFlow workflow files and verify every referenced file and symbol exists."""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

HQFLOW_PKG = "hqflow@0.8.0"


def is_python_source(path: Path) -> bool:
    if path.suffix == ".py":
        return True
    try:
        with path.open("r", encoding="utf-8") as handle:
            first_line = handle.readline()
    except (OSError, UnicodeDecodeError):
        return False
    return first_line.startswith("#!") and "python" in first_line


def python_symbols(text: str, filename: str) -> tuple[set[str], str | None]:
    try:
        tree = ast.parse(text, filename=filename)
    except SyntaxError as exc:
        return set(), f"syntax error while parsing Python source: {exc.msg}"
    symbols: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.add(node.name)
        elif isinstance(node, ast.ClassDef):
            symbols.add(node.name)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols.add(item.name)
                    symbols.add(f"{node.name}.{item.name}")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    symbols.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            symbols.add(node.target.id)
    return symbols, None


def text_has_symbol(text: str, symbol: str) -> bool:
    escaped = re.escape(symbol)
    patterns = (
        rf"(?m)^\s*(?:export\s+)?(?:async\s+)?(?:function|class|interface|type|enum)\s+{escaped}",
        rf"(?m)^\s*(?:export\s+)?(?:const|let|var)\s+{escaped}",
        rf"(?m)^\s*(?:function\s+)?{escaped}\s*\(\s*\)\s*\{{",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def iter_references(doc: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    refs: list[tuple[str, dict[str, Any]]] = []
    entry = doc.get("entryPoint")
    if isinstance(entry, dict):
        refs.append(("entryPoint", entry))
    for idx, wf in enumerate(doc.get("workflows") or []):
        if isinstance(wf, dict) and isinstance(wf.get("entryPoint"), dict):
            refs.append((f"workflows[{idx}].entryPoint", wf["entryPoint"]))
    for idx, conn in enumerate(doc.get("connections") or []):
        if isinstance(conn, dict):
            for s_idx, src in enumerate(conn.get("sources") or []):
                if isinstance(src, dict):
                    refs.append((f"connections[{idx}].sources[{s_idx}]", src))
    for idx, step in enumerate(doc.get("steps") or []):
        if not isinstance(step, dict):
            continue
        step_id = step.get("id", str(idx))
        for s_idx, src in enumerate(step.get("sources") or []):
            if isinstance(src, dict):
                refs.append((f"steps[{step_id}].sources[{s_idx}]", src))
        for t_idx, test_ref in enumerate(step.get("tests") or []):
            if isinstance(test_ref, dict):
                refs.append((f"steps[{step_id}].tests[{t_idx}]", test_ref))
        for e_idx, edge in enumerate(step.get("edgeCases") or []):
            if isinstance(edge, dict):
                for s_idx, src in enumerate(edge.get("sources") or []):
                    if isinstance(src, dict):
                        refs.append((f"steps[{step_id}].edgeCases[{e_idx}].sources[{s_idx}]", src))
    return refs


def run_hqflow_validate(root: Path) -> list[str]:
    cmd = ["npx", "--yes", HQFLOW_PKG, "validate", "--root", str(root), "--json"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [f"hqflow validate failed to run: {exc}"]
    output = proc.stdout.strip()
    if not output:
        detail = proc.stderr.strip() or f"exit {proc.returncode}"
        return [f"hqflow validate returned no JSON ({detail})"]
    try:
        report = json.loads(output)
    except json.JSONDecodeError as exc:
        return [f"hqflow validate returned invalid JSON: {exc}"]
    issues: list[str] = []
    for diag in report.get("issues") or report.get("diagnostics") or []:
        if isinstance(diag, dict) and diag.get("severity") == "error":
            loc = diag.get("file") or diag.get("path") or ""
            issues.append(f"hqflow validate error: {loc} {diag.get('message', diag)}".strip())
    if (proc.returncode != 0 or report.get("valid") is False) and not issues:
        issues.append(f"hqflow validate failed (valid={report.get('valid')}, exit={proc.returncode})")
    return issues


def resolve_repo_file(root: Path, rel: str) -> Path | None:
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        return None
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate


def check_repo(root: Path, run_validate: bool = True) -> tuple[list[str], dict[str, int]]:
    errors: list[str] = []
    codehq = root / ".codehq"
    if not codehq.is_dir():
        return [f"missing .codehq directory under {root}"], {"workflows": 0, "refs": 0, "symbols": 0}
    if run_validate:
        errors.extend(run_hqflow_validate(root))

    docs: list[Path] = []
    repo_map = codehq / "repository-map.json"
    if repo_map.is_file():
        docs.append(repo_map)
    workflows_dir = codehq / "workflows"
    workflow_files = sorted(workflows_dir.glob("*.json")) if workflows_dir.is_dir() else []
    docs.extend(workflow_files)
    if not workflow_files:
        errors.append("no workflow JSON files found under .codehq/workflows/")

    py_cache: dict[Path, tuple[set[str], str | None]] = {}
    text_cache: dict[Path, tuple[str, int]] = {}
    ref_count = 0
    symbol_count = 0

    for doc_path in docs:
        rel_doc = str(doc_path.relative_to(root))
        try:
            doc = json.loads(doc_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"DRIFT {rel_doc}: unreadable JSON ({exc})")
            continue
        if not isinstance(doc, dict):
            errors.append(f"DRIFT {rel_doc}: root JSON value must be an object")
            continue

        for ref_loc, ref in iter_references(doc):
            ref_count += 1
            rel_file = ref.get("file")
            if not isinstance(rel_file, str):
                errors.append(f"DRIFT {rel_doc} {ref_loc}: missing file string")
                continue
            target = resolve_repo_file(root, rel_file)
            if target is None or not target.is_file():
                errors.append(f"DRIFT {rel_doc} {ref_loc} {rel_file}: source file missing or invalid path")
                continue

            if target not in text_cache:
                try:
                    raw = target.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    errors.append(f"DRIFT {rel_doc} {ref_loc} {rel_file}: unreadable file ({exc})")
                    continue
                text_cache[target] = (raw, len(raw.splitlines()))
            raw, line_count = text_cache[target]

            line = ref.get("line")
            end_line = ref.get("endLine")
            if isinstance(line, int) and (line < 1 or line > line_count):
                errors.append(f"DRIFT {rel_doc} {ref_loc} {rel_file}: line {line} out of bounds (1..{line_count})")
            if isinstance(end_line, int) and (end_line < 1 or end_line > line_count):
                errors.append(f"DRIFT {rel_doc} {ref_loc} {rel_file}: endLine {end_line} out of bounds (1..{line_count})")
            if isinstance(line, int) and isinstance(end_line, int) and end_line < line:
                errors.append(f"DRIFT {rel_doc} {ref_loc} {rel_file}: endLine {end_line} < line {line}")

            symbol = ref.get("symbol")
            if not symbol:
                continue
            if not isinstance(symbol, str):
                errors.append(f"DRIFT {rel_doc} {ref_loc} {rel_file}: symbol must be a string")
                continue
            symbol_count += 1
            if is_python_source(target):
                if target not in py_cache:
                    py_cache[target] = python_symbols(raw, rel_file)
                symbols, parse_err = py_cache[target]
                if parse_err is not None:
                    errors.append(f"DRIFT {rel_doc} {ref_loc} {rel_file}:{symbol}: {parse_err}")
                elif symbol not in symbols:
                    errors.append(f"DRIFT {rel_doc} {ref_loc} {rel_file}:{symbol}: symbol not found")
            elif not text_has_symbol(raw, symbol):
                errors.append(f"DRIFT {rel_doc} {ref_loc} {rel_file}:{symbol}: symbol not found")

    return errors, {"workflows": len(workflow_files), "refs": ref_count, "symbols": symbol_count}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--skip-hqflow", action="store_true", help="Skip running npx hqflow validate")
    args = parser.parse_args(argv)
    errors, stats = check_repo(args.root.resolve(), run_validate=not args.skip_hqflow)
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    print(
        f"HQFLOW_CHECK_OK: {stats['workflows']} workflows, "
        f"{stats['refs']} refs, {stats['symbols']} symbols verified"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
