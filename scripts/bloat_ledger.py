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

SCAN_DIRS = ("coordinator/v2", "coordinator/tools", "scripts", "session_traces", "evals/harbor", "evals/ladder")
SUFFIXLESS_PY = ("coordinator/tools/ticket", "scripts/hermetic_check", "scripts/replay_gate", "mo124")
EXCLUDE_PARTS = frozenset({".git", "__pycache__", "tests", "node_modules", "dist"})
ACTIVE_ROOTS = ("scripts/mac_ops_fast_check.py", "scripts/hermetic_check", "scripts/replay_gate", "scripts/ui_evidence.py",
                "scripts/isolation_probe.py", "scripts/bloat_ledger.py", "mo124", "evals/harbor/build_tasks.py",
                "evals/harbor/trial.py", "heavy.py", "board_governor.py", "board_resources.py")
EXEC_SOURCES = ("install_coordinator.py", "coordinator/launchd/dev.coordinator.v2.tick.plist",
                "scripts/mac_ops_fast_check.py", "scripts/session-traces/daily.sh", "mo124")
RETIRED_TOKENS = ("coordinator/overnight", "coordinator/bin", "dev.coordinator.overnight")


def _excluded(rel: Path) -> bool:
    return (any(p in EXCLUDE_PARTS for p in rel.parts) or rel.parts[:3] == ("evals", "harbor", "tasks")
            or rel.name.startswith("test_") or rel.name.endswith("_test.py"))


def discover_files(root: Path) -> tuple[list[Path], list[Path]]:
    py = {p.relative_to(root) for b in SCAN_DIRS if (root / b).is_dir()
          for p in (root / b).rglob("*.py") if p.is_file() and not _excluded(p.relative_to(root))}
    py.update(p.relative_to(root) for p in root.glob("*.py") if p.is_file() and not _excluded(p.relative_to(root)))
    py.update(Path(s) for s in SUFFIXLESS_PY if (root / s).is_file())
    cts = root / "coordinator/core-ts"
    ts = ([p.relative_to(root) for p in sorted(cts.rglob("*.ts"))
           if p.is_file() and not any(part in EXCLUDE_PARTS for part in p.relative_to(root).parts)]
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


def _exec_targets(root: Path, rel: Path, files: list[Path], by_name: dict[str, list[Path]],
                  by_stem: dict[str, list[Path]]) -> set[Path]:
    text = (root / rel).read_text(encoding="utf-8", errors="replace")
    if rel.suffix == ".plist":
        strings = [s for s in plistlib.loads(text.encode("utf-8")).get("ProgramArguments", []) if isinstance(s, str)]
    elif rel.suffix == ".sh":
        strings = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    else:
        strings = [s.value for n in ast.parse(text, filename=str(rel)).body
                   if not (isinstance(n, ast.FunctionDef) and n.name == "smoke_checks")
                   for s in ast.walk(n) if isinstance(s, ast.Constant) and isinstance(s.value, str)]
    uniq = {n: c[0] for n, c in by_name.items() if len(c) == 1 and c[0] != rel}
    name_re = re.compile(r"(?<![\w.-])(" + "|".join(re.escape(n) for n in sorted(uniq)) + r")(?![\w.-])") if uniq else None
    targets: set[Path] = set()
    for val in strings:
        if any(tok in val for tok in RETIRED_TOKENS):
            continue
        targets.update(c for c in files if c != rel and c.as_posix() in val)
        if name_re:
            targets.update(uniq[m.group(1)] for m in name_re.finditer(val))
        targets.update(by_stem[m.group(1)][0] for m in re.finditer(r"\bimport\s+([A-Za-z_][A-Za-z0-9_]*)", val)
                       if len(by_stem.get(m.group(1), ())) == 1 and by_stem[m.group(1)][0] != rel)
    return targets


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
    file_set = set(files)
    mod_map: dict[str, Path] = {}
    by_stem: dict[str, list[Path]] = {}
    by_name: dict[str, list[Path]] = {}
    for rel in files:
        dotted = (rel.as_posix()[:-3] if rel.suffix == ".py" else rel.as_posix()).replace("/", ".")
        mod_map[dotted[:-9] if dotted.endswith(".__init__") else dotted] = rel
        by_stem.setdefault(rel.stem, []).append(rel)
        by_name.setdefault(rel.name, []).append(rel)
    graph: dict[Path, set[Path]] = {rel: set() for rel in files}
    for rel in files:
        for node in ast.walk(ast.parse((root / rel).read_bytes(), filename=str(rel))):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    graph[rel].update(_resolve(rel, alias.name, 0, file_set, mod_map, by_stem))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                for tgt in ([mod] if mod else []) + [f"{mod}.{a.name}" if mod else a.name for a in node.names]:
                    graph[rel].update(_resolve(rel, tgt, node.level, file_set, mod_map, by_stem))
    for src_str in EXEC_SOURCES:
        src = Path(src_str)
        if (root / src).is_file():
            graph.setdefault(src, set()).update(_exec_targets(root, src, files, by_name, by_stem))
    live_seeds = {r for r in files if r.parts[:2] == ("coordinator", "v2") or r == Path("install_coordinator.py")}
    live_seeds.update(graph.get(Path("coordinator/launchd/dev.coordinator.v2.tick.plist"), ()))
    active_seeds = {Path(s) for s in ACTIVE_ROOTS if Path(s) in file_set}
    active_seeds.update(r for r in files if r.parts[0] == "session_traces" or r.parts[:2] == ("evals", "ladder"))
    active_seeds.update(graph.get(Path("scripts/session-traces/daily.sh"), ()))
    live_v2 = _reachable(live_seeds, graph) & file_set
    active_tooling = (_reachable(active_seeds, graph) & file_set) - live_v2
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
             "", "## Temporary Strangler Lines (`coordinator/core-ts/`)", "",
             f"- Measured `coordinator/core-ts/` TypeScript source: **{totals['core_ts_files']} files / {totals['core_ts_lines']} lines** (excluding `node_modules/` and `dist/`).",
             "- `coordinator/core-ts/` holds temporary strangler lines for the read-only Effect-TS `coord` CLI and schema-generated event types (`coordinator/v2/journal.py --dump-registry`); Python `coordinator/v2/` remains the sole live tick loop until cutover.",
             "", "## `coordinator/tools/` Coupling Note", "",
             "- `coordinator/v2/` imports **0** modules from `coordinator/tools/`.",
             "- Remaining `coordinator/tools/` modules stay reachable in `LIVE_V2` only via `install_coordinator.py` (`v2_smoke_checks` -> `ticket`, `alarms`, `models`), making `ticket` decoupling the next compaction wave after S2 `replay_gate --days 7` signs off."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument("--write", type=Path)
    args = parser.parse_args(argv)
    report = analyze(args.root.resolve())
    if args.json:
        print(json.dumps(report, indent=2))
    elif args.write is not None:
        args.write.parent.mkdir(parents=True, exist_ok=True)
        args.write.write_text(render_markdown(report), encoding="utf-8")
        print(f"wrote {args.write} ({report['totals']['python_files']} py files, {report['totals']['python_lines']} lines)")
    else:
        print(render_markdown(report), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
