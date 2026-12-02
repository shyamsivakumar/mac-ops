"""Measure coordinator dependencies and shared state writers from Python source."""
import ast
from collections import Counter, defaultdict
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
DIRS = ("coordinator/bin", "coordinator/overnight")
BASELINE = "policy/design_matrix_baseline.json"
TIERS = (
    "journal merge_watch attempts claims quota coord_logs gh_gateway gh_isolation prompt_paths answer_format pr_refs",
    "route models executor coordq turn_cap orb_bridge orb_dispatch handoff_check",
    "gate gate_policy gate_bar gate_score gate_vote gate_reviewers lane_gate ticket ticket_spec proof_file proof_run verify_fix close_check",
    "lane_driver lane_fix lane_merge lane_dead lane_cards lane_verdict lane_watch lane_briefs",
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
        if path.suffix in {".py", ""} and not any(part.startswith(".") for part in path.parts) and (ref or (root / path).exists()):
            data = git(root, "show", f"{ref}:{path}") if ref else (root / path).read_bytes()
            if path.suffix or path.name in {"coordq", "ticket", "overnight", "scorecard"} or (data.startswith(b"#!") and b"python" in data.partition(b"\n")[0]):
                yield path, ast.parse(data, filename=str(path))

def words(node):
    return {atom.value for atom in ast.walk(node) if isinstance(atom, ast.Constant) and isinstance(atom.value, str)}

def assignments(nodes):
    bindings = defaultdict(list)
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
            for target in targets:
                if isinstance(target, ast.Name):
                    bindings[target.id].append(node.value)
    return bindings

def python_program(arguments, values):
    remaining = iter(arguments)
    for entry in remaining:
        option = entry.value if isinstance(entry, ast.Constant) and isinstance(entry.value, str) else ""
        if option == "-m":
            return {module.replace(".", "/") for module in values(next(remaining, ast.Constant("")))}
        if option in {"-", "-c"}:
            break
        if option in {"-X", "-W", "--check-hash-based-pycs"}:
            next(remaining, None)
        elif not option.startswith("-"):
            return values(entry)
    return set()

def calls(tree, exports):
    nodes = list(ast.walk(tree))
    bindings, aliases = assignments(nodes), {}
    for node in nodes:
        if isinstance(node, ast.ImportFrom) and node.module:
            aliases.update({alias.asname or alias.name: f"{node.module}.{alias.name}" for alias in node.names})
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            aliases.update({alias.asname: alias.name for alias in node.names if alias.asname})

    def canonical(name):
        head, dot, tail = name.partition(".")
        return ".".join((aliases.get(head, head) + dot + tail).split(".")[-2:])

    def values(node):
        exprs = [node]
        for atom in ast.walk(node):
            if isinstance(atom, ast.Name):
                exprs.extend(bindings.get(atom.id, ()))
        refs = {canonical(ast.unparse(atom)) for expr in exprs for atom in ast.walk(expr)
                if isinstance(atom, (ast.Name, ast.Attribute))}
        files = {ref.removesuffix(".__file__") for ref in refs if ref.endswith(".__file__")}
        imported = {value for ref in refs for value in exports.get(ref, ())}
        return files | imported | {value for expr in exprs for value in words(expr)}

    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            prefix = (getattr(node, "module", None) or "").replace(".", "/")
            yield "import", {prefix} | {f"{prefix}/{alias.name.replace('.', '/')}" for alias in node.names}
        if not isinstance(node, ast.Call):
            continue
        name = canonical(ast.unparse(node.func))
        method = name.rsplit(".", 1)[-1]
        args, keywords = node.args, {kw.arg: kw.value for kw in node.keywords}
        if args and method in {"SourceFileLoader", "spec_from_file_location", "import_module", "run_path"}:
            loaded = values(args[-1])
            yield "import", {value.replace(".", "/") for value in loaded} if method == "import_module" else loaded
        arg = args[0] if args else keywords.get("args")
        if method in RUN and arg is not None:
            for cmd in bindings[arg.id] if isinstance(arg, ast.Name) else (arg,):
                parts = cmd.elts if isinstance(cmd, (ast.List, ast.Tuple)) else [cmd]
                programs = {Path(value.split()[0]).name for part in parts[:1] for value in values(part) if value.strip()}
                if "sys.executable" in map(ast.unparse, parts[:1]) or any(name.startswith("python") for name in programs):
                    programs = python_program(parts[1:], values)
                yield "subprocess", programs
                # `coordq start` is a call into the executor (DP3, already a subprocess edge), not a second launcher.
                if "t3mcp" in programs and "t3_thread_launch" in words(cmd):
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
    modules, exports = defaultdict(set), defaultdict(set)
    for path, tree in trees.items():
        modules[path.stem].add(path)
        for name, expressions in assignments(tree.body).items():
            exports[f"{path.stem}.{name}"].update(value for expr in expressions for value in words(expr))
    return {(kind, path, target) for path, tree in trees.items() for kind, names in calls(tree, exports)
            for name in names for target in ({name} if kind == "writer" else modules.get(Path(name).stem, ()))}

def tier(path):
    return TIER.get(path.stem, len(TIERS))

def rebound(root=ROOT):
    """Modules whose functions lane_driver rebinds into its own globals: they run in its namespace, so they are one
    design parameter with it until they stop being rebound. Read from lane_driver.py, not declared here."""
    path = Path(root) / "coordinator/overnight/lane_driver.py"
    try:
        node = next(n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.FunctionDef) and n.name == "_bind_lane_actions")
    except (OSError, StopIteration):
        return {}
    names = {c.value for n in ast.walk(node) if isinstance(n, ast.Set) for c in n.elts if isinstance(c, ast.Constant)}
    return {f"coordinator/overnight/{m}.py": "coordinator/overnight/lane_driver.py" for m in names}


def violations(rows, fold=None):
    fold = rebound() if fold is None else fold
    move = lambda node: type(node)(fold[str(node)]) if str(node) in fold else node
    rows = {(kind, move(source), move(target)) for kind, source, target in rows}
    rows = {(kind, source, target) for kind, source, target in rows if source != target}
    writers = Counter(target for kind, _, target in rows if kind == "writer")
    return {f"{kind} {source} -> {target}" for kind, source, target in rows
            if (writers[target] > 1 if kind == "writer" else tier(source) < tier(target))}

if __name__ == "__main__":
    rows = measure()
    print(*(f"{kind:10} {tier(source)} -> {tier(target) if kind != 'writer' else 'state'}  {source} -> {target}"
            for kind, source, target in sorted(rows)), sep="\n")
    findings = violations(rows)
    print(f"{len(findings)} violations", *sorted(findings), sep="\n")
