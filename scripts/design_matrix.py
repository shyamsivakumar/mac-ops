"""Measure coordinator dependencies and shared state writers from Python source."""
import ast
from collections import Counter, defaultdict
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
DIRS = ("coordinator/bin", "coordinator/overnight")
BASELINE = "policy/design_matrix_baseline.json"
PROGRAMS = {"coordq", "ticket", "overnight", "scorecard"}
TIERS = (
    "journal merge_watch attempts claims quota coord_logs gh_gateway gh_isolation prompt_paths answer_format pr_refs",
    "route models executor coordq turn_cap orb_bridge orb_dispatch handoff_check",
    "gate gate_policy gate_bar gate_score gate_vote gate_reviewers lane_gate ticket ticket_spec proof_file proof_run verify_fix close_check",
    "lane_driver lane_fix lane_merge lane_dead lane_briefs",
    "decision_queue board alarms stall curator",
    "supervisor overnight coord-watch coordinator-refresh hourly_selftest inbox inbox_poll inbox_worker inbox_outbox inbox_replay script_results tick_health board_integrity live_smoke status_line turn_summary invariant_check",
    "policy_gym scorecard",
)
TIER = {name: tier for tier, names in enumerate(TIERS) for name in names.split()}
RUN = "run Popen call check_call check_output health_run run_read run_write".split()
WRITES = {
    "decisions.json": "board_update route_update write_board migrate_stale",
    "lanes-ledger.json": "save_ledger",
    "queue.json": "coordq.save",
    "providers-blocked.json": "write_blocked block_provider cool_provider unblock probe_started",
    "T3 launch": "t3_thread_launch orb_dispatch.launch lane_driver.main lane_driver.act_on_pr",
}
WRITE_CALLS = {method: state for state, methods in WRITES.items() for method in methods.split()}

def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root)

def sources(root, ref):
    listing = ("ls-tree", "-rz", "--name-only", ref) if ref else ("ls-files", "-z", "-co", "--exclude-standard")
    for path in map(Path, filter(None, git(root, *listing, "--", *DIRS).decode().split("\0"))):
        if any(part.startswith(".") for part in path.parts) or path.suffix not in {".py", ""} or (not ref and not (root / path).exists()):
            continue
        data = git(root, "show", f"{ref}:{path}") if ref else (root / path).read_bytes()
        if path.suffix or path.name in PROGRAMS or (data.startswith(b"#!") and b"python" in data.partition(b"\n")[0]):
            yield path, ast.parse(data, filename=str(path))

def words(node):
    return {atom.value for atom in ast.walk(node) if isinstance(atom, ast.Constant) and isinstance(atom.value, str)}

def calls(tree):
    nodes = list(ast.walk(tree))
    bindings, aliases = defaultdict(list), {}
    for node in nodes:
        if isinstance(node, ast.Assign):
            for target in (target for target in node.targets if isinstance(target, ast.Name)):
                bindings[target.id].append(node.value)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            aliases.update({alias.asname: alias.name for alias in node.names if alias.asname})
    def values(node):
        return words(node) | {value for atom in ast.walk(node) if isinstance(atom, ast.Name)
                              for bound in bindings.get(atom.id, ()) for value in words(bound)}

    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            prefix = (getattr(node, "module", None) or "").replace(".", "/")
            yield "import", {prefix} | {f"{prefix}/{alias.name.replace('.', '/')}" for alias in node.names}
        if not isinstance(node, ast.Call):
            continue
        head, dot, suffix = ast.unparse(node.func).partition(".")
        name = aliases.get(head, head) + dot + suffix
        method = name.rsplit(".", 1)[-1]
        args, keywords = node.args, {kw.arg: kw.value for kw in node.keywords}
        if method in {"SourceFileLoader", "spec_from_file_location", "import_module", "run_path"}:
            yield "import", {value.replace(".", "/") if method == "import_module" else value
                             for arg in args[-1:] for value in values(arg)}
        arg = args[0] if args else keywords.get("args")
        if method in RUN and arg is not None:
            for cmd in bindings[arg.id] if isinstance(arg, ast.Name) else (arg,):
                parts = cmd.elts if isinstance(cmd, (ast.List, ast.Tuple)) else [cmd]
                programs = {Path(value.split()[0]).name for part in parts[:1] for value in values(part) if value.strip()}
                if "sys.executable" in map(ast.unparse, parts[:1]) or any(name.startswith("python") for name in programs):
                    programs = {value.replace(".", "/") if "-m" in words(cmd) else value for part in parts[1:] for value in words(part)}
                yield "subprocess", programs
                if ("coordq" in programs and "start" in words(cmd)) or ("t3mcp" in programs and "t3_thread_launch" in words(cmd)):
                    yield "writer", {"T3 launch"}
        state = WRITE_CALLS.get(name) or WRITE_CALLS.get(method)
        if state or (method in {"call", "t3", "t3_call"} and arg is not None and "t3_thread_launch" in values(arg)):
            yield "writer", {state or "T3 launch"}
        if method == "open":
            opened = [node.func.value, *args] if isinstance(node.func, ast.Attribute) and name not in {"io.open", "os.open"} else args
            mode = keywords.get("mode", opened[1] if len(opened) > 1 else ast.Constant("r"))
            writable = any(set(flags) & set("wax+") for flags in values(mode)) or any(flag in ast.unparse(mode) for flag in ("O_WRONLY", "O_RDWR"))
            arg = (opened[0] if opened else keywords.get("file")) if writable else None
        elif method in {"replace", "rename", "copyfile", "move"}:
            arg = args[-1] if args else keywords.get("dst") or keywords.get("target")
        elif method in {"write_text", "write_bytes", "unlink"} and isinstance(node.func, ast.Attribute):
            arg = node.func.value
        else:
            continue
        if arg is not None:
            yield "writer", {Path(value).name for value in values(arg)} & WRITES.keys()

def measure(root=ROOT, ref=None):
    trees = {path: tree for path, tree in sources(root, ref) if path.name != "selftest.py" and "proofs" not in path.parts}
    modules = defaultdict(set)
    for path in trees:
        modules[path.stem].add(path)
    return {(kind, path, target) for path, tree in trees.items() for kind, names in calls(tree)
            for name in names for target in ({name} if kind == "writer" else modules.get(Path(name).stem, ()))}

def tier(path):
    return TIER.get(path.stem, len(TIERS))

def violations(rows):
    writers = Counter(target for kind, _, target in rows if kind == "writer")
    return {f"{kind} {source} -> {target}" for kind, source, target in rows
            if (writers[target] > 1 if kind == "writer" else tier(source) < tier(target))}

if __name__ == "__main__":
    rows = measure()
    for kind, source, target in sorted(rows):
        print(f"{kind:10} {tier(source)} -> {tier(target) if kind != 'writer' else 'state'}  {source} -> {target}")
    findings = violations(rows)
    print(f"{len(findings)} violations", *sorted(findings), sep="\n")
