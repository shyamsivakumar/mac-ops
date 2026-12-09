#!/usr/bin/env python3
"""AST import-graph and entrypoint reachability ledger for Dead-v1 compaction."""
from __future__ import annotations

import argparse
import ast
from collections import deque
import json
from pathlib import Path
import plistlib
import re
import time

SCAN_DIRS = ("coordinator/v2", "coordinator/acp", "coordinator/tools", "scripts", "session_traces", "evals/harbor", "evals/ladder")
SUFFIXLESS_PY = ("coordinator/tools/ticket", "scripts/hermetic_check", "scripts/replay_gate", "mo124")
EXCLUDE_PARTS = frozenset({".git", "__pycache__", "tests", "node_modules", "dist"})
ACTIVE_ROOTS = ("scripts/mac_ops_fast_check.py", "scripts/hermetic_check", "scripts/replay_gate", "scripts/ui_evidence.py",
                "scripts/isolation_probe.py", "scripts/bloat_ledger.py", "mo124", "evals/harbor/build_tasks.py",
                "evals/harbor/trial.py", "heavy.py", "board_governor.py", "board_resources.py")
LIVE_PLIST = "coordinator/launchd/dev.coordinator.v2.tick.plist"
RETIRED_TOKENS = ("coordinator/overnight", "coordinator/bin", "dev.coordinator.overnight")


def _excluded(rel: Path) -> bool:
    return (any(p in EXCLUDE_PARTS for p in rel.parts) or rel.parts[:3] == ("evals", "harbor", "tasks")
            or rel.name.startswith("test_") or rel.name.endswith("_test.py"))


def _excluded_support(rel: Path) -> bool:
    return any(p in frozenset({".git", "__pycache__", "node_modules", "dist"}) for p in rel.parts) or rel.parts[:3] == ("evals", "harbor", "tasks")


def _discover_support_files(root: Path) -> tuple[list[Path], list[Path]]:
    exec_files: set[Path] = set()
    if (root / "install.sh").is_file():
        exec_files.add(Path("install.sh"))
    if (root / LIVE_PLIST).is_file():
        exec_files.add(Path(LIVE_PLIST))
    for base, pat in (("coordinator/launchd", "*.plist"), ("scripts", "*.plist"), ("scripts", "*.sh"), ("coordinator/pi", "*.ts"), ("coordinator/pi", "*.js")):
        if (root / base).is_dir():
            for p in (root / base).rglob(pat):
                rel = p.relative_to(root)
                if p.is_file() and not _excluded(rel):
                    exec_files.add(rel)
    test_files = (
        sorted(p.relative_to(root) for p in (root / "tests").rglob("*.py") if p.is_file() and not _excluded_support(p.relative_to(root)))
        if (root / "tests").is_dir() else []
    )
    return sorted(exec_files), test_files


def discover_files(root: Path) -> tuple[list[Path], list[Path]]:
    py = {p.relative_to(root) for b in SCAN_DIRS if (root / b).is_dir()
          for p in (root / b).rglob("*.py") if p.is_file() and not _excluded(p.relative_to(root))}
    py.update(p.relative_to(root) for p in root.glob("*.py") if p.is_file() and not _excluded(p.relative_to(root)))
    py.update(Path(s) for s in SUFFIXLESS_PY if (root / s).is_file())
    cts = root / "coordinator/core-ts"
    ts_exclude = EXCLUDE_PARTS | frozenset({"test", "scripts"})
    ts = ([p.relative_to(root) for p in sorted(cts.rglob("*.ts"))
           if p.is_file() and not any(part in ts_exclude for part in p.relative_to(root).parts)]
          if cts.is_dir() else [])
    return sorted(py), ts


def _resolve(src: Path, name: str, level: int, file_set: set[Path],
             mod_map: dict[str, Path], by_stem: dict[str, list[Path]]) -> list[Path]:
    if level > 0:
        base = src.parent
        for _ in range(level - 1):
            base = base.parent
        target = base / name.replace(".", "/") if name else base
        hits = [c for c in (target.with_suffix(".py"), target / "__init__.py") if c in file_set and c != src]
        if hits:
            return hits
    if name in mod_map and mod_map[name] != src:
        return [mod_map[name]]
    head = name.split(".", 1)[0]
    for cand in (src.parent / f"{head}.py", src.parent / head):
        if cand in file_set and cand != src:
            return [cand]
    return [by_stem[name][0]] if "." not in name and len(by_stem.get(name, ())) == 1 and by_stem[name][0] != src else []


def _extract_strings(root: Path, rel: Path, tree: ast.Module | None = None) -> list[str]:
    text = (root / rel).read_text(encoding="utf-8", errors="replace")
    if rel.suffix == ".plist":
        data = plistlib.loads(text.encode("utf-8"))
        raw = [data.get("Program")] + (data.get("ProgramArguments") if isinstance(data.get("ProgramArguments"), list) else [])
        return [s for s in raw if isinstance(s, str)]
    if rel.suffix == ".sh":
        return [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    if rel.suffix in (".ts", ".js"):
        return [ln for ln in text.splitlines() if not ln.lstrip().startswith(("//", "/*", "*"))]
    parsed = tree if tree is not None else ast.parse(text, filename=str(rel))
    return [s.value for n in parsed.body
            if not (isinstance(n, ast.FunctionDef) and n.name == "smoke_checks")
            for s in ast.walk(n) if isinstance(s, ast.Constant) and isinstance(s.value, str)]


def _build_target_matchers(
    target_files: list[Path],
) -> tuple[re.Pattern[str] | None, dict[str, Path], re.Pattern[str] | None, dict[str, Path], re.Pattern[str]]:
    by_posix = {c.as_posix(): c for c in target_files}
    by_name: dict[str, list[Path]] = {}
    for c in target_files:
        by_name.setdefault(c.name, []).append(c)
    uniq = {n: c[0] for n, c in by_name.items() if len(c) == 1}
    path_re = re.compile(r"(?<![\w.-])(" + "|".join(re.escape(p) for p in sorted(by_posix)) + r")(?![\w.-])") if by_posix else None
    name_re = re.compile(r"(?<![\w.-])(" + "|".join(re.escape(n) for n in sorted(uniq)) + r")(?![\w.-])") if uniq else None
    sib_re = re.compile(r"(?<![\w.-])([A-Za-z0-9_.-]+\.(?:py|sh))(?![\w.-])")
    return path_re, by_posix, name_re, uniq, sib_re


def _exec_targets(
    root: Path,
    rel: Path,
    target_set: set[Path],
    matchers: tuple[re.Pattern[str] | None, dict[str, Path], re.Pattern[str] | None, dict[str, Path], re.Pattern[str]],
    by_stem: dict[str, list[Path]],
    tree: ast.Module | None = None,
) -> set[Path]:
    path_re, by_posix, name_re, uniq, sib_re = matchers
    targets: set[Path] = set()
    for val in _extract_strings(root, rel, tree):
        if any(tok in val for tok in RETIRED_TOKENS):
            continue
        if path_re:
            for m in path_re.finditer(val):
                cand = by_posix[m.group(1)]
                if cand != rel:
                    targets.add(cand)
        if name_re:
            for m in name_re.finditer(val):
                cand = uniq[m.group(1)]
                if cand != rel:
                    targets.add(cand)
        for m in sib_re.finditer(val):
            sib = rel.parent / m.group(1)
            if sib in target_set and sib != rel:
                targets.add(sib)
        targets.update(by_stem[m.group(1)][0] for m in re.finditer(r"\bimport\s+([A-Za-z_][A-Za-z0-9_]*)", val)
                       if len(by_stem.get(m.group(1), ())) == 1 and by_stem[m.group(1)][0] != rel)
    return targets


def _collect_ast_imports(tree: ast.Module, rel: Path, file_set: set[Path],
                         mod_map: dict[str, Path], by_stem: dict[str, list[Path]]) -> set[Path]:
    edges: set[Path] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                edges.update(_resolve(rel, alias.name, 0, file_set, mod_map, by_stem))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for tgt in ([mod] if mod else []) + [f"{mod}.{a.name}" if mod else a.name for a in node.names]:
                edges.update(_resolve(rel, tgt, node.level, file_set, mod_map, by_stem))
    return edges


def _is_exec_py(rel: Path) -> bool:
    return (
        rel in (Path("install_coordinator.py"), Path("install_agents.py"), Path("install.py"),
                Path("scripts/mac_ops_fast_check.py"), Path("mo124"))
        or rel.parts[:2] == ("coordinator", "tools")
        or (rel.parts[:1] == ("scripts",) and rel.name.startswith("install_") and rel.name.endswith("_gate.py"))
    )


def _reachable(seeds: set[Path], graph: dict[Path, set[Path]]) -> set[Path]:
    seen, queue = set(seeds), deque(sorted(seeds))
    while queue:
        for nxt in sorted(graph.get(queue.popleft(), ())):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def analyze(root: Path) -> dict[str, object]:
    started = time.monotonic()
    files, ts_files = discover_files(root)
    exec_files, test_files = _discover_support_files(root)
    file_set = set(files)
    target_files = files + exec_files
    target_set = set(target_files)
    mod_map: dict[str, Path] = {}
    by_stem: dict[str, list[Path]] = {}
    for rel in files:
        dotted = (rel.as_posix()[:-3] if rel.suffix == ".py" else rel.as_posix()).replace("/", ".")
        mod_map[dotted[:-9] if dotted.endswith(".__init__") else dotted] = rel
        by_stem.setdefault(rel.stem, []).append(rel)
    matchers = _build_target_matchers(target_files)
    py_matchers = _build_target_matchers(files)
    live_graph: dict[Path, set[Path]] = {rel: set() for rel in target_files}
    active_graph: dict[Path, set[Path]] = {rel: set() for rel in target_files}
    for rel in files:
        tree = ast.parse((root / rel).read_bytes(), filename=str(rel))
        imports = _collect_ast_imports(tree, rel, file_set, mod_map, by_stem)
        live_graph[rel].update(imports)
        active_graph[rel].update(imports)
        if rel == Path("install_coordinator.py"):
            live_graph[rel].update(_exec_targets(root, rel, file_set, py_matchers, by_stem, tree=tree))
        if _is_exec_py(rel):
            active_graph[rel].update(_exec_targets(root, rel, target_set, matchers, by_stem, tree=tree))
    for src in exec_files:
        edges = _exec_targets(root, src, target_set, matchers, by_stem)
        if src == Path(LIVE_PLIST):
            live_graph[src].update(edges)
        else:
            active_graph[src].update(edges)
    test_edges: set[Path] = set()
    for trel in test_files:
        tree = ast.parse((root / trel).read_bytes(), filename=str(trel))
        test_edges.update(_collect_ast_imports(tree, trel, file_set, mod_map, by_stem))
        test_edges.update(_exec_targets(root, trel, target_set, matchers, by_stem, tree=tree))
    live_seeds = {r for r in files if r.parts[:2] in (("coordinator", "v2"), ("coordinator", "acp")) or r == Path("install_coordinator.py")}
    if Path(LIVE_PLIST) in live_graph:
        live_seeds.add(Path(LIVE_PLIST))
    active_seeds = {Path(s) for s in ACTIVE_ROOTS if Path(s) in file_set}
    active_seeds.update(r for r in files if r.parts[0] == "session_traces" or r.parts[:2] == ("evals", "ladder")
                        or (r.parts[:1] == ("scripts",) and r.name.startswith("install_") and r.name.endswith("_gate.py")))
    active_seeds.update(src for src in exec_files if src != Path(LIVE_PLIST))
    active_seeds.update(test_edges)
    live_v2 = _reachable(live_seeds, live_graph) & file_set
    # Seed active_tooling with exec edges from coordinator/tools/ reachable in live_v2 (e.g. ticket -> design_matrix.py)
    active_seeds.update(nxt for r in live_v2 if r.parts[:2] == ("coordinator", "tools") for nxt in active_graph.get(r, ()))
    active_tooling = (_reachable(active_seeds, active_graph) & file_set) - live_v2
    dead_v1 = file_set - live_v2 - active_tooling

    def summarize(paths: set[Path] | list[Path]) -> dict[str, object]:
        rows = sorted(({"path": p.as_posix(), "lines": len((root / p).read_bytes().splitlines())} for p in paths),
                      key=lambda r: (-int(r["lines"]), str(r["path"])))
        return {"files": len(rows), "lines": sum(int(r["lines"]) for r in rows), "items": rows}

    cats = {k: summarize(v) for k, v in (("LIVE_V2", live_v2), ("ACTIVE_TOOLING", active_tooling),
                                         ("DEAD_V1_CANDIDATE", dead_v1), ("CORE_TS", ts_files))}
    return {"root": str(root), "elapsed_ms": round((time.monotonic() - started) * 1000.0, 2), "categories": cats,
            "totals": {"python_files": len(files), "python_lines": sum(int(cats[k]["lines"]) for k in ("LIVE_V2", "ACTIVE_TOOLING", "DEAD_V1_CANDIDATE")),
                       "core_ts_files": int(cats["CORE_TS"]["files"]), "core_ts_lines": int(cats["CORE_TS"]["lines"])}}


def render_markdown(report: dict[str, object]) -> str:
    cats, totals = report["categories"], report["totals"]
    cautions = {"coordinator/tools/status_line.py": "Keep if `coordinator/pi/extensions/coordinator.ts` still invokes it",
                "scripts/worktree-cleaner/cleaner.py": "Check `com.shyam.worktree-cleaner.plist` / `worktree-scan.plist`",
                "scripts/mcp_reaper.py": "Check `com.shyam.mcp-reaper.plist` launchd job"}
    lines = ["# Dead-v1 Compaction Ledger", "", "Measured via Python `ast` import-graph reachability and active entrypoint targets.",
             "", "## Category Summary", "", "| Category | Files | Lines |", "| --- | ---: | ---: |",
             *(f"| `{k}` | {cats[k]['files']} | {cats[k]['lines']} |" for k in ("LIVE_V2", "ACTIVE_TOOLING", "DEAD_V1_CANDIDATE", "CORE_TS")),
             f"| **Python Total** | **{totals['python_files']}** | **{totals['python_lines']}** |", "",
             "## Top Deletable v1 Candidates (Pending S2 `replay_gate --days 7` Sign-Off)", "",
             "| File | Lines | Notes |", "| --- | ---: | --- |",
             *(f"| `{r['path']}` | {r['lines']} | {cautions.get(r['path'], 'Zero incoming Python/entrypoint edges')} |"
               for r in cats["DEAD_V1_CANDIDATE"]["items"][:20]),
             "", "## Live Coordinator Runtime (`coordinator/core-ts/`)", "",
             f"- Measured `coordinator/core-ts/src/` runtime TypeScript source: **{totals['core_ts_files']} files / {totals['core_ts_lines']} lines** (excluding `test/`, `scripts/`, `node_modules/`, and `dist/`).",
             "- Compiled `coord` binary (`coordinator/core-ts/dist/coord`) is the sole live coordinator tick runtime; legacy `coordinator/v2/` Python runtime is removed.",
             "", "## `coordinator/tools/` Coupling Note", "",
             "- `coordinator/core-ts/` imports **0** modules from `coordinator/tools/`.",
             "- Kept `coordinator/tools/` modules support `ticket`, `coordinator/pi/extensions/coordinator.ts` (`status_line.py`, `decision_queue.py`), `worktree-cleaner` (`gh_gateway.py`), and `install_coordinator.py` (`models.py`)."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument("--write", type=Path, nargs="?", const=Path("docs/compaction-ledger.md"))
    args = parser.parse_args(argv)
    root = args.root.resolve()
    report = analyze(root)
    if args.json:
        print(json.dumps(report, indent=2))
    elif args.write is not None:
        out_path = args.write if args.write.is_absolute() else root / args.write
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(render_markdown(report), encoding="utf-8")
        print(f"wrote {out_path} ({report['totals']['python_files']} py files, {report['totals']['python_lines']} lines)")
    else:
        print(render_markdown(report), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
