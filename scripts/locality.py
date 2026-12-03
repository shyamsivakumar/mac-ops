import argparse
import ast
from collections import Counter
from functools import lru_cache
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess

from design_matrix import DIRS, ROOT, frdp_blocks, frdp_cells

POLICY = "policy/fr_dp.json"
COORDQ = "coordinator/bin/coordq"
PR = re.compile(r"\(#(\d+)\)$|^Merge pull request #(\d+)\b")
HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)

def git(*args):
    return subprocess.run(["git", "--no-lazy-fetch", "--literal-pathspecs", *args], cwd=ROOT,
                          capture_output=True, check=True, timeout=30).stdout

def history(base, tip, squash_only):
    rows = []
    log = git("log", "--first-parent", "--no-show-signature", "--format=%H%x09%P%x09%s", tip, "--")
    for line in log.decode(errors="replace").splitlines():
        head, parents, subject = line.split("\t", 2)
        if head == base:
            return reversed(rows)
        match = PR.search(subject)
        if match and parents and (not squash_only or " " not in parents):
            rows.append((int(match[1] or match[2]), parents.split()[0], head))
    raise ValueError("base is outside the tip's first-parent history")

@lru_cache(maxsize=128)
def source_lines(blob, path):
    data = git("cat-file", "blob", blob)
    if not path.endswith(".py") and not (data.startswith(b"#!") and b"python" in data.partition(b"\n")[0]):
        return None
    names = {line: "" for line, text in enumerate(data.split(b"\n"), 1) if text.strip()}
    for node in ast.parse(data, filename=path).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([node.lineno, *(item.lineno for item in node.decorator_list)])
            names.update(dict.fromkeys(names.keys() & range(start, node.end_lineno + 1), node.name))
    return names

def changed_files(parent, head):
    raw = git("diff", "--raw", "--no-renames", "--no-abbrev", "-z", parent, head, "--", *DIRS)
    fields = raw.split(b"\0")
    for offset in range(0, len(fields) - 1, 2):
        header, name = fields[offset:offset + 2]
        path = Path(os.fsdecode(name))
        if path.suffix not in {"", ".py"} or "selftest" in path.name or "proofs" in path.parts:
            continue
        old_mode, new_mode, old, new, _ = header.decode().split()
        if {old_mode[1:], new_mode} - {"000000", "100644", "100755"}:
            continue
        sides = [source_lines(blob, str(path)) if blob.strip("0") else None for blob in (old, new)]
        if sides == [None, None]:
            continue
        patch = git("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--unified=0",
                    "--inter-hunk-context=0", parent, head, "--", str(path))
        touched = set()
        for hunk in HUNK.finditer(patch):
            for side, lines in enumerate(sides):
                if lines is not None:
                    start, size = hunk.group(2 * side + 1, 2 * side + 2)
                    touched.update(lines[line] for line in range(int(start), int(start) + int(size or 1))
                                   if line in lines)
        yield str(path), touched or {""}

def report(base, tip, squash_only, seam, pair):
    policy = json.loads(git("show", f"{tip}:{POLICY}"))
    owners = {unit: fr for fr, entry in policy.items() for unit in entry["units"]}
    edges = frdp_cells(ROOT, policy, tip)
    order = [fr for block in frdp_blocks(sorted(policy), edges) for fr in block]
    cells = [(a, b) for i, a in enumerate(order) for b in order[i + 1:] if (a, b) in edges]
    rows = []
    for number, parent, head in history(base, tip, squash_only):
        files = dict(changed_files(parent, head))
        functions = {f"{path}::{name}" for path, names in files.items() for name in names if name}
        seam_names = {name for names in files.values() for name in names} | {Path(path).name for path in files}
        if not files or seam and not seam.intersection(seam_names):
            continue
        units = {(Path(path).stem, name) for path, names in files.items() for name in names}
        frs = {owners.get(f"{module}:{name}", owners.get(module)) for module, name in units} - {None}
        rows.append(dict(pr=number, commit=head, code_files=sorted(files), frs=sorted(frs), coordq=COORDQ in files,
                         coupled_cells=sorted(f"{a} -> {b}" for a, b in cells if {a, b} <= frs),
                         pair=bool(pair and pair <= functions)))
    count = len(rows)
    multi = sum(len(row["frs"]) >= 2 for row in rows)
    coordq = sum(row["coordq"] for row in rows)
    totals = {field: Counter(value for row in rows for value in row[field])
              for field in ("code_files", "frs", "coupled_cells")}
    totals.update(code_prs=count, median_frs=median(len(row["frs"]) for row in rows) if rows else None,
                  multi_fr_prs=multi, multi_fr_pct=round(100 * multi / count, 2) if count else None,
                  coordq_prs=coordq, coordq_pct=round(100 * coordq / count, 2) if count else None,
                  pair_prs=sum(row["pair"] for row in rows))
    return [*rows, {"total": totals}]

def main():
    parser = argparse.ArgumentParser(description="Measure which coordinator code and FRs change together in merged PRs.")
    parser.add_argument("range", metavar="BASE..TIP", help="first-parent range, excluding BASE")
    parser.add_argument("--squash-only", action="store_true", help="exclude multi-parent merge commits")
    parser.add_argument("--seam", help="comma-separated function names or source filenames (any match)")
    parser.add_argument("--pair", help="count PRs touching both repo-relative path::function selectors, separated by a comma")
    args = parser.parse_args()
    refs = args.range.split("..")
    seam = {name.strip() for name in args.seam.split(",")} if args.seam is not None else set()
    pair = {name.strip() for name in args.pair.split(",")} if args.pair is not None else set()
    if len(refs) != 2 or not all(refs):
        parser.error("expected BASE..TIP")
    if "" in seam or (args.pair is not None and (len(args.pair.split(",")) != 2 or len(pair) != 2
                       or any(not re.fullmatch(r"[^:]+::[A-Za-z_]\w*", name) for name in pair))):
        parser.error("expected nonempty seam names and two distinct path::function selectors for --pair")
    try:
        base, tip = (git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()
                     for ref in refs)
        rows = report(base, tip, args.squash_only, seam, pair)
    except (OSError, subprocess.SubprocessError, SyntaxError, ValueError, TypeError, KeyError) as exc:
        raise SystemExit(f"locality: measurement unavailable: {exc}") from None
    print("\n".join(json.dumps(row, sort_keys=True) for row in rows))

if __name__ == "__main__":
    main()
