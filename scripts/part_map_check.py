import argparse
from collections import defaultdict
import json
from pathlib import Path
import subprocess
import sys

if __package__:
    from .design_matrix import DIRS, ROOT, measure
else:
    from design_matrix import DIRS, ROOT, measure

MAP = Path("coordinator/PARTS.md")
ADDITIONAL_FILES = {
    "Close": ("coordinator/bin/prompt_paths.py", "coordinator/bin/pr_refs.py"),
    "Dispatch": ("coordinator/bin/core_runner.py", "coordinator/bin/core_store.py"),
    "Drive": ("coordinator/overnight/proofs/item_failure.py",),
    "Gate": ("coordinator/bin/answer_format.py", "coordinator/bin/core_policy.py", "coordinator/bin/lane_briefs.py",
             "coordinator/bin/proof_file.py", "coordinator/bin/proof_run.py"),
    "Intake": ("coordinator/bin/handoff_check.py",),
    "Model": ("coordinator/bin/core_scheduler.py",),
    "Recover": ("coordinator/bin/unstick-brief.md",),
    "Report": ("coordinator/bin/core_status.py", "coordinator/bin/fail_ledger.py", "coordinator/bin/gym.py",
               "coordinator/bin/judge_canary.py"),
    "Schedule": ("coordinator/bin/coordstart", "coordinator/bin/core_gh.py", "coordinator/bin/core_gh_cli.py", "coordinator/bin/gh_gateway.py",
                 "coordinator/bin/gh_isolation.py", "coordinator/bin/hourly_selftest.py",
                 "coordinator/overnight/README.md"),
    "Stall": ("coordinator/bin/core_stall.py",),
}
ADDITIONAL_STATE = {
    "Cards": ("run/mute-state.json",),
    "Dispatch": ("dispatch-receipts.json", "orb-bucket-*.json", "orb-read-cache.json", "refill-state.json"),
    "Inbox": ("inbox.db",),
    "Intake": ("last-key-*.json",),
    "Journal": ("events-YYYY-MM.jsonl",),
    "Model": ("policy/quota.jsonl",),
    "Recover": ("supervisor-cursor.json",),
    "Stall": ("run/stall-state.json",),
}


def ownership(files, policy):
    modules, members = defaultdict(list), defaultdict(list)
    assignments = [(Path(name), part) for part, names in ADDITIONAL_FILES.items() for name in names]
    for path in sorted(path for path in files if path.suffix in {".py", ""}):
        modules[path.stem].append(path)
    seen = set()
    for part, row in policy.items():
        if not isinstance(row.get("units"), list) or not row["units"]:
            raise ValueError(f"{part}: expected a nonempty list of units")
        for unit in row["units"]:
            if not isinstance(unit, str) or unit in seen:
                raise ValueError(f"{part}: invalid or duplicate unit {unit!r}")
            seen.add(unit)
            module, colon, member = unit.partition(":")
            if len(modules[module]) != 1 or colon and not member.isidentifier():
                raise ValueError(f"{part}: missing or ambiguous file for unit {unit}")
            if colon:
                members[part].append(unit)
            else:
                assignments.append((modules[module][0], part))
    owners = {}
    for path, part in assignments:
        if path not in files or part not in policy:
            raise ValueError(f"{part}: missing policy part or file for {path}")
        if path in owners:
            raise ValueError(f"{path}: assigned more than once ({owners[path]}, {part})")
        owners[path] = part
    if unowned := sorted(files - owners.keys()):
        raise ValueError(f"no part owns: {', '.join(map(str, unowned))}")
    return owners, members


def render(root):
    policy = json.loads((root / "policy/fr_dp.json").read_bytes())
    if not isinstance(policy, dict) or not policy:
        raise ValueError("policy/fr_dp.json must contain named parts")
    listed = subprocess.check_output(["git", "ls-files", "-z", "-co", "--exclude-standard", "--", *DIRS],
                                     cwd=root, timeout=10).decode().split("\0")
    files = {Path(name) for name in listed if name and ((root / name).exists() or (root / name).is_symlink())}
    owners, members = ownership(files, policy)
    callers = defaultdict(set)
    for kind, source, target in measure(root):
        if kind in {"import", "subprocess"} and owners[source] != owners[target]:
            callers[owners[target]].add(owners[source])
    lines = [
        "# Coordinator part map", "",
        "Find the job in the promise column, then open an owned file or a scoped function.",
        "A file has one default owner. A scoped function follows its own part in the policy.",
        "Caller names are other parts with a direct import or subprocess edge in the Python graph.",
        "The state column lists named persistent files and patterns.", "",
        "Generate with `python3 scripts/part_map_check.py --print`.", "",
        "| Part | Promise | Owned files | Scoped functions | Called by | State files |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for part, row in sorted(policy.items()):
        paths = [f"[{path}]({path.relative_to('coordinator')})" for path in sorted(files) if owners[path] == part]
        functions = [f"`{unit}`" for unit in sorted(members[part])]
        state = [*row.get("state", []), *ADDITIONAL_STATE.get(part, ())]
        states = [f"`{name}`" for name in sorted(set(state) - {"T3 launch"})]
        columns = [part, row["fr"].rstrip(".") + "."]
        columns.extend(", ".join(values) or "None listed" for values in (paths, functions, sorted(callers[part]), states))
        lines.append("| " + " | ".join(columns) + " |")
    return "\n".join(lines) + "\n", len(files), len(policy)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check the coordinator part map against the policy and source graph.")
    parser.add_argument("--print", action="store_true", dest="print_map", help="print the current map to stdout")
    args = parser.parse_args(argv)
    try:
        expected, count, parts = render(ROOT)
        if args.print_map:
            print(expected, end="")
        elif (ROOT / MAP).read_text(encoding="utf-8") != expected:
            raise ValueError(f"{MAP} differs from source; regenerate with --print")
        else:
            print(f"part map: {parts} parts, {count} files, 0 unowned, callers match the graph")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, SyntaxError, subprocess.SubprocessError) as exc:
        print("part map:", (str(exc).splitlines() or [type(exc).__name__])[0], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
