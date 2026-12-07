#!/usr/bin/env python3
"""The mac-ops check, and the proof file it writes.

Every check this script runs is written to a proof file: the check, the
command that ran it, and whether it passed, failed or did not run. The
builder commits that file with the change and the gate brief reads it, so
the reviewer reads the record of the checks instead of one claimed line.
"""
import argparse
import ast
from fnmatch import fnmatch
import importlib.util
from collections import Counter
from importlib.machinery import SourceFileLoader
from unittest.mock import patch
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
PINNED_PYTHON = os.environ.get("MAC_OPS_CHECK_PYTHON", "/usr/bin/python3")

# The overnight runner is Python without a .py suffix, so the changed file
# list has to name it by hand.
SUFFIXLESS_PYTHON = (
    "coordinator/overnight/overnight",
    "coordinator/bin/coord-watch",
    "coordinator/bin/scorecard",
    "coordinator/pi/bin/coord-tick",
)
LOADED_SCRIPTS = (
    "coordinator/bin/coordq",
    "coordinator/bin/ticket",
)

DEFAULT_PROOF = "evidence/check-proof.md"
FAST_CORE_FLAG = "MAC_OPS_FAST_CORE"
FAST_CORE_OFF = frozenset({"0", "false", "no", "off"})
FAST_CORE_BUDGET = 120.0

# Every lint tool runs through uvx at the version pinned here, so the check
# never installs an unpinned tool. This table is the only place a version lives.
TOOL_VERSIONS = {"ruff": "0.14.0", "mypy": "1.18.2"}
RUFF_VERSION = TOOL_VERSIONS["ruff"]
# Only the pyflakes and bugbear rule sets are on.
RUFF_RULES = "F,B"
# mypy checks these modules only; each one is added once it is clean.
MYPY_TARGETS = ("board_resources.py", "coordinator/bin/core_gh.py", "coordinator/bin/core_gh_cli.py", "coordinator/bin/core_policy.py", "coordinator/bin/core_runner.py", "coordinator/bin/core_scheduler.py", "coordinator/bin/core_stall.py", "coordinator/bin/core_status.py", "coordinator/bin/core_store.py")
RUFF_BASELINE = "scripts/ruff-baseline.txt"
FINDING_RULES = "scripts/finding_rules.json"


class NotRun(Exception):
    """A check that could not run: recorded as `not run`, not as a failure."""


def uvx_command(tool, *args):
    """The command that runs `tool` through uvx at its pinned version."""
    return ["uvx", f"{tool}@{TOOL_VERSIONS[tool]}", *args]


# No time caps (Shyam 2026-12-07): a check runs as long as it makes progress. It is stopped only when its whole
# process group uses no CPU and writes no output for STALL_SECONDS (a real hang), never because the host is slow.
STALL_SECONDS = int(os.environ.get("MAC_OPS_STALL_SECONDS", "900"))
STALL_POLL = 15


def _group_cpu_seconds(pgid):
    pids = subprocess.run(["pgrep", "-g", str(pgid)], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.split()
    if not pids:
        return 0.0
    total = 0.0
    for stamp in subprocess.run(["ps", "-o", "time=", "-p", ",".join(pids)], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.split():
        parts = [float(x) for x in stamp.replace("-", ":").split(":")]
        while len(parts) < 3:
            parts.insert(0, 0.0)
        total += parts[-3] * 3600 + parts[-2] * 60 + parts[-1]
    return total


def _run_until_stalled(command, *, cwd=ROOT, env=None, capture=False):
    """Run until done; kill only after STALL_SECONDS with no CPU and no output. Raises TimeoutExpired on a stall."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=out if capture else None, stderr=err if capture else None,
                                start_new_session=True)
        last, idle = None, 0
        while True:
            try:
                proc.wait(timeout=STALL_POLL)
                break
            except subprocess.TimeoutExpired:
                pass
            mark = (_group_cpu_seconds(proc.pid), os.fstat(out.fileno()).st_size, os.fstat(err.fileno()).st_size)
            idle = idle + STALL_POLL if mark == last else 0
            last = mark
            if idle >= STALL_SECONDS:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
                raise subprocess.TimeoutExpired(command, idle, output=f"stalled: no CPU or output for {idle} s")
        texts = []
        for handle in (out, err):
            handle.seek(0)
            texts.append(handle.read().decode("utf-8", "replace") if capture else None)
    return subprocess.CompletedProcess(command, proc.returncode, texts[0], texts[1])


def _remaining(deadline, cap=300):
    if deadline is None:
        return cap
    left = deadline - time.monotonic()
    if left <= 0:
        raise subprocess.TimeoutExpired("fast-core", FAST_CORE_BUDGET)
    return min(cap, max(0.01, left))


def _run_bounded(command, *, cwd=ROOT, env=None, timeout=300):
    proc = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)


def _exec(command, *, cwd=ROOT, env=None, timeout=300, deadline=None):
    if deadline is not None:
        return _run_bounded(command, cwd=cwd, env=env, timeout=_remaining(deadline, timeout))
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True,
                          timeout=timeout, stdin=subprocess.DEVNULL)


def require_tool(tool, deadline=None):
    """Raise NotRun unless uvx can run `tool` at its pinned version.

    A tool the machine cannot run is `not run` in the proof file, never a pass.
    """
    if shutil.which("uvx") is None:
        raise NotRun("uvx is not installed")
    probe = _exec(uvx_command(tool, "--version"), deadline=deadline)
    if probe.returncode != 0:
        raise NotRun(f"{tool} {TOOL_VERSIONS[tool]} is not available through uvx")


def ruff_command(*extra):
    """The pinned Ruff command for this repository.

    The overnight runner and the other commands are Python without a `.py`
    suffix, so the `.` scan leaves them out. They are named here, so a typo
    in a runner is a finding like any other.
    """
    runners = [name for name in SUFFIXLESS_PYTHON if (ROOT / name).is_file()]
    return uvx_command("ruff", "check", "--select", RUFF_RULES,
                       "--output-format", "json",
                       "--extend-exclude", "evals/harbor/tasks/*/tests/files",
                       ".", *runners, *extra)


def ruff_counts(deadline=None):
    """Run the pinned Ruff over the repository and count its findings.

    Raises NotRun when Ruff cannot be reached, so the proof file records
    `not run` instead of a pass the run did not earn.
    """
    require_tool("ruff", deadline=deadline)
    command = ruff_command()
    result = _exec(command, deadline=deadline)
    if result.returncode not in (0, 1):
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(f"ruff exited {result.returncode}: {detail[0] if detail else 'no output'}")
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"ruff exited {result.returncode} without a JSON report") from None
    if result.returncode == 1 and not report:
        raise RuntimeError("ruff exited 1 but reported no findings")
    return ruff_findings(report)


def ruff_findings(payload):
    """Count the findings of a Ruff JSON run by path, rule and message."""
    counts = Counter()
    for item in payload:
        name = repo_path(item["filename"])
        counts[(name, item["code"], item["message"])] += 1
    return counts


def repo_path(name):
    """The repository-relative path of a file Ruff reported."""
    path = Path(name)
    if path.is_absolute():
        try:
            return str(path.relative_to(ROOT))
        except ValueError:
            return str(path)
    return str(path)


def read_baseline(path=None):
    """Read the baseline file: finding key to how many of it are known.

    The fields are separated by a tab, so a path or a message with a space
    in it still round trips.
    """
    path = Path(path or ROOT / RUFF_BASELINE)
    baseline = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        count, name, code, message = line.split("\t")
        baseline[(name, code, message)] = int(count)
    return baseline


def write_baseline(counts, path=None):
    """Write the baseline file: one line per finding, with its count."""
    path = Path(path or ROOT / RUFF_BASELINE)
    lines = [
        "# Ruff baseline for mac-ops.",
        "#",
        "# The findings Ruff reports today, so the check fails only on findings",
        "# that are not in this file. Rule sets: F and B.",
        f"# Ruff version: {RUFF_VERSION}.",
        "# Regenerate with: python3 scripts/mac_ops_fast_check.py --write-ruff-baseline",
        "#",
        "# Format: <count>\\t<path>\\t<rule>\\t<message>",
        "",
    ]
    for (name, code, message), count in sorted(counts.items()):
        lines.append(f"{count}\t{name}\t{code}\t{message}")
    path.write_text("\n".join(lines) + "\n")


def new_findings(counts, baseline):
    """The findings the baseline does not have, and how many are new."""
    extra = []
    for key, count in sorted(counts.items()):
        if count > baseline.get(key, 0):
            extra.append((key, count - baseline.get(key, 0)))
    return extra


def check_ruff(deadline=None):
    """Compare the Ruff run against the baseline.

    A finding the baseline does not have fails the check. A tool that is not
    there is recorded as `not run` instead.
    """
    counts = ruff_counts(deadline=deadline)
    baseline = read_baseline()
    extra = new_findings(counts, baseline)
    for (name, code, message), count in extra:
        print(f"fast-check: new ruff finding: {name} {code} {message} (x{count})", flush=True)
    if extra:
        name, code, message = extra[0][0]
        raise RuntimeError(
            f"{sum(count for _, count in extra)} Ruff findings are not in the baseline; "
            f"first: {name} {code} {message}")
    return f"{sum(counts.values())} findings, all in the baseline"


def mypy_command():
    """The pinned mypy command. Imports are followed silently, so only the
    target modules are reported on."""
    return uvx_command("mypy", "--strict", "--follow-imports=silent", "--ignore-missing-imports",
                       "--python-version", "3.9", *MYPY_TARGETS)


def check_mypy(deadline=None):
    """Run the pinned mypy over the target modules; any error fails the check."""
    require_tool("mypy", deadline=deadline)
    result = _exec(mypy_command(), deadline=deadline)
    if result.returncode == 0:
        return f"{len(MYPY_TARGETS)} modules, no issues"
    lines = result.stdout.strip().splitlines()
    errors = [line for line in lines if ": error:" in line]
    if result.returncode == 1 and errors:
        for line in errors:
            print(f"fast-check: mypy: {line}", flush=True)
        raise RuntimeError(f"{len(errors)} mypy errors; first: {errors[0]}")
    detail = (result.stderr or result.stdout).strip().splitlines()
    raise RuntimeError(f"mypy exited {result.returncode}: {detail[0] if detail else 'no output'}")


FINDING_RULE_CHECKS = ("grep", "lint", "type", "property")


def validate_finding_rule(rule):
    missing = [key for key in ("id", "check", "message") if not rule.get(key)]
    if missing:
        raise ValueError(f"finding rule {rule.get('id', '?')}: missing {', '.join(missing)}")
    if rule["check"] not in FINDING_RULE_CHECKS:
        raise ValueError(f"finding rule {rule['id']}: check {rule['check']!r} is not one of "
                         f"{', '.join(FINDING_RULE_CHECKS)}")
    if rule["check"] == "grep" and not (rule.get("paths") and rule.get("pattern")):
        raise ValueError(f"finding rule {rule['id']}: a grep rule needs paths and pattern")
    if rule.get("scope", "added") not in ("added", "file"):
        raise ValueError(f"finding rule {rule['id']}: scope must be 'added' or 'file'")


def added_lines(path, base):
    diff = git("diff", "--no-renames", "-U0", base, "--", path).decode(errors="replace")
    return "\n".join(line[1:] for line in diff.splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


def check_finding_rules(paths, rules=None, base=None):
    if rules is None:
        rules = json.loads((ROOT / FINDING_RULES).read_text())
    for rule in rules:
        validate_finding_rule(rule)
    found = []
    for rule in rules:
        if rule["check"] != "grep":
            continue
        for path in paths:
            if fnmatch(str(path), rule["paths"]) and (ROOT / path).is_file():
                whole_file = base is None or rule.get("scope") == "file"
                text = (ROOT / path).read_text(errors="replace") if whole_file else added_lines(path, base)
                if re.search(rule["pattern"], text):
                    found.append(f"{rule['id']}: {rule['message']} ({path})")
    return found


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def load_isolation():
    """The fake `gh` and temp logs every suite this check launches runs under."""
    loader = SourceFileLoader("gh_isolation", str(ROOT / "coordinator/bin/gh_isolation.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def live_log_counts(isolation):
    """The live log rows a run would add: its own caller's rows, the skip
    log's line count, and the usage log's total line count.

    The live coordinator writes to both files while the check runs, so the
    gh usage log is counted by the caller name the run's rows carry. The
    skip log has no caller field, so its line count is compared as it is.
    The total is reported and not compared: a row another caller wrote
    while the run was going is the live coordinator's, and a row the run
    leaked under another caller name shows up in the total.
    """
    usage = Path.home() / "Library/Logs/coordinator/gh-usage.jsonl"
    skips = Path.home() / "Library/Logs/coordinator/skips.log"
    rows = 0
    total = 0
    if usage.is_file():
        for line in usage.read_text().splitlines():
            if not line.strip():
                continue
            total += 1
            try:
                if json.loads(line).get("caller") == isolation.CALLER:
                    rows += 1
            except ValueError:
                continue
    lines = len(skips.read_text().splitlines()) if skips.is_file() else 0
    return rows, lines, total


# The suite this check runs discovers well over this many tests. A run that
# imports a module badly, or fails to discover the suite at all, reports far
# fewer, and would otherwise leave the live logs untouched and pass.
MIN_TESTS = 150


HEAVY_MODULES = ("tests.test_install_deny_rules", "tests.test_lane_watch_runner",
                 "tests.test_merge_watch", "tests.test_coordq_capacity",
                 "tests.test_runner_ticket", "tests.test_supervisor_events_proof",
                 "tests.test_close_check", "tests.test_gate_trust",
                 "tests.test_frdp_baseline", "tests.test_tick_external_call_bounds",
                 "tests.test_policy_gym_proof", "tests.test_locality_meter",
                 "tests.test_fast_check_quick")


def shard_modules(modules, shards=None):
    """Deal test modules into balanced shards, slowest modules first."""
    count = shards or int(os.environ.get("MAC_OPS_UNITTEST_SHARDS") or min(4, max(2, os.cpu_count() or 4)))
    count = max(1, min(count, len(modules)))
    ordered = [m for m in HEAVY_MODULES if m in modules] + [m for m in modules if m not in HEAVY_MODULES]
    return [ordered[i::count] for i in range(count)]


def check_isolation(run, isolation, env):
    """A full run makes no real `gh` call and writes no live log row.

    The suites are the ones that reached GitHub and the live skip log
    before the environment was set for them. Their own result is recorded
    in the detail, and a red suite fails this check and names the failing
    tests. The run must also discover the suite and finish it, so a run that
    never got as far as the tests cannot pass by leaving the live files alone.

    Each suite runs under `env`, which names a temp root and nothing else,
    so the entry point has to install the isolation itself. The check then
    looks for the fake `gh` the entry point wrote into that root: an entry
    point that lost its installer leaves the root empty, reaches the real
    `gh` and the live logs, and fails here. Supplying the fake `gh` and the
    temp log paths from this side would hide exactly that regression.

    The fake `gh` writes every call it was not asked to answer to a file in
    the same root, so a suite that captures the fake's stderr cannot hide
    the refusal. A refusal is a failure of this check: it means the run
    reached for a call the fake does not answer, and the isolation is not
    complete.
    """
    before = live_log_counts(isolation)
    results = {}
    roots = {}
    refused = []
    modules = sorted(f"tests.{path.stem}" for path in (ROOT / "tests").glob("test*.py"))
    unittest_shards = {"unittest" if i == 0 else f"unittest-{i + 1}": shard
                       for i, shard in enumerate(shard_modules(modules))}
    suites = (*((name, ["python3", "-m", "unittest", *shard], 300)
                for name, shard in unittest_shards.items()),
              ("selftest", ["python3", "coordinator/overnight/overnight", "selftest"], 180))
    for name, _, _ in suites:
        # The root carries the run's own prefix, because the isolation tests
        # read the log paths and expect the run's name in them.
        roots[name] = isolation.make_dir(f"{isolation.CALLER}-check-{name}-")
    with ThreadPoolExecutor(max_workers=len(suites)) as pool:
        futures = {name: pool.submit(run, command, timeout=timeout, check=False, capture=True,
                                     child_env={**env, isolation.ROOT_VAR: str(roots[name])})
                   for name, command, timeout in suites}
        results = {name: future.result() for name, future in futures.items()}
    for name, root in roots.items():
        for fake in ("gh", "t3mcp"):
            if not (root / "bin" / fake).is_file():
                raise AssertionError(
                    f"the {name} entry point did not install the isolation: no fake "
                    f"`{fake}` in {root}, so the run reached the real one")
        refusals = root / "refusals.log"
        if refusals.is_file():
            refused.extend(refusals.read_text().splitlines())
    # The tests for this feature must pass under the environment the check
    # gives them. A run that is red here is a finding about the isolation,
    # not the machine's own state, so it fails the check.
    isolation_tests = run(
        ["python3", "-m", "unittest", "tests.test_tick_external_call_bounds.IsolationTests"],
        timeout=120, check=False, capture=True,
        child_env={**env, isolation.ROOT_VAR: str(roots["unittest"])})
    after = live_log_counts(isolation)
    if after[:2] != before[:2]:
        raise AssertionError(
            f"the run wrote to the live logs: gh-usage rows for {isolation.CALLER} "
            f"{before[0]} -> {after[0]}, skips.log lines {before[1]} -> {after[1]}")
    if refused:
        raise AssertionError(
            f"the run needed a call the fake `gh` does not answer: {refused[0]}")
    if isolation_tests.returncode != 0:
        tail = (isolation_tests.stdout + isolation_tests.stderr).strip().splitlines()[-3:]
        raise AssertionError(
            f"the isolation tests failed under the check's own environment: "
            f"{' | '.join(tail)}")
    shards = [results[name] for name in unittest_shards]
    suite = subprocess.CompletedProcess("unittest", max(abs(r.returncode) for r in shards),
                                        "".join(r.stdout for r in shards), "".join(r.stderr for r in shards))
    selftest = results["selftest"]
    counts = [int(n) for n in re.findall(r"^Ran (\d+) tests? in ", suite.stdout + suite.stderr, re.MULTILINE)]
    ran = re.match(r"(\d+)", str(sum(counts))) if len(counts) == len(shards) else None
    if ran is None or int(ran.group(1)) < MIN_TESTS:
        found = ran.group(1) if ran else "no test count"
        raise AssertionError(
            f"the suite did not run: {found} tests, expected at least {MIN_TESTS} "
            f"(unittest exited {suite.returncode})")
    if suite.returncode != 0:
        failing = [line for line in (suite.stdout + suite.stderr).splitlines()
                   if line.startswith(('FAIL:', 'ERROR:'))]
        raise AssertionError(
            f"the unittest suite is red (exited {suite.returncode}): "
            f"{' | '.join(failing)}")
    if selftest.returncode != 0:
        raise AssertionError(
            f"the overnight selftest did not run: exited {selftest.returncode}")
    for root in roots.values():
        shutil.rmtree(root, ignore_errors=True)
    return (f"gh-usage rows for {isolation.CALLER} {before[0]}, skips.log lines "
            f"{before[1]}, unchanged after the run; gh-usage lines in total "
            f"{before[2]} -> {after[2]}; both entry points installed the fake "
            f"`gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation "
            f"tests passed; {ran.group(1)} tests ran (unittest exited "
            f"{suite.returncode}, selftest exited {selftest.returncode})")


def installed_selftest(root):
    tmp = Path(tempfile.mkdtemp(prefix="installed-selftest-"))
    home = tmp / "home"
    code = ("import json, sys\nfrom pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\nimport install_coordinator\n"
            "print(json.dumps([[str(s), str(d), m] for s, d, m in "
            "install_coordinator.plan(Path(sys.argv[1]), Path(sys.argv[2]))]))\n")
    base_env = {"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"}
    built = subprocess.run([PINNED_PYTHON, "-B", "-c", code, str(root), str(home)],
                           cwd=root, env=base_env, capture_output=True, text=True, timeout=None,
                           stdin=subprocess.DEVNULL)
    if built.returncode != 0:
        first = built.stderr.strip().splitlines()
        return False, "plan could not be built: " + (first[0] if first else "no output")
    for src, dst, _ in json.loads(built.stdout):
        if Path(src).is_file():
            Path(dst).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dst)
    isolation = load_isolation()
    env = isolation.environment({**base_env, "HOME": str(home),
                                 "COORD_INBOX_DIR": str(tmp / "inbox"),
                                 isolation.ROOT_VAR: str(tmp / "isolation")})
    try:
        result = subprocess.run([PINNED_PYTHON, "selftest.py"], cwd=home / ".local/bin",
                                env=env, capture_output=True, text=True, timeout=None,
                                stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        shutil.rmtree(tmp, ignore_errors=True)
        return False, "installed selftest timed out"
    lines = (result.stdout + result.stderr).splitlines()
    failed = [line for line in lines if line.startswith("FAIL")]
    passed = len([line for line in lines if line.startswith("PASS")])
    ok = result.returncode == 0 and not failed
    detail = failed[0] if failed else f"exit {result.returncode}, {passed} PASS"
    shutil.rmtree(tmp, ignore_errors=True)
    return ok, detail


def imports(path):
    try:
        tree = ast.parse(path.read_bytes(), filename=str(path))
    except SyntaxError:
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            package = module_name(path.parent / "__init__.py") if path.name != "__init__.py" else module_name(path)
            module = node.module or ""
            if node.level:
                module = importlib.util.resolve_name("." * node.level + module, package)
            if module:
                names.add(module)
                names.update(f"{module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.right, ast.Constant) and isinstance(node.right.value, str) and node.right.value.endswith(".py"):
            rel = node.right.value[2:] if node.right.value.startswith("./") else node.right.value
            if rel and not Path(rel).is_absolute() and ".." not in Path(rel).parts and (ROOT / rel).is_file():
                names.add(module_name(ROOT / rel))
    return names


def module_name(path):
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


class Proof:
    """The record of the checks one run made.

    Independent checks run at once and each row records its own seconds.
    """

    def __init__(self, path):
        self.path = path
        self.started = time.monotonic()
        self.rows = []
        self.failed = False
        self.incomplete = False

    def check(self, name, command, action):
        """Run one check and record what happened to it."""
        if self.failed:
            self.rows.append((name, command, "not run", "an earlier check failed", 0.0))
            return False
        row = self.run_one(name, command, action)
        self.record(row)
        return row[2] == "passed"

    def run_one(self, name, command, action):
        started = time.monotonic()
        try:
            outcome = action()
        except subprocess.TimeoutExpired:
            status, detail = "failed", "the command timed out"
        except NotRun as exc:
            status, detail = "not run", str(exc)
        except Exception as exc:
            status, detail = "failed", (str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__)
        else:
            status, detail = "passed", outcome if isinstance(outcome, str) else ""
        return (name, command, status, detail, time.monotonic() - started)

    def record(self, row):
        self.rows.append(row)
        if row[2] == "failed":
            self.failed = True
        elif row[2] == "not run":
            self.incomplete = True

    def parallel(self, checks, workers=4):
        """Run independent checks at once; rows keep the listed order."""
        if self.failed:
            for name, command, _ in checks:
                self.rows.append((name, command, "not run", "an earlier check failed", 0.0))
            return
        with ThreadPoolExecutor(max_workers=workers) as pool:
            rows = list(pool.map(lambda check: self.run_one(*check), checks))
        for row in rows:
            self.record(row)

    def write(self, head, dirty):
        """Write the proof file of this run."""
        result = "failed" if self.failed else "incomplete" if self.incomplete else "passed"
        lines = [
            "# Check proof",
            "",
            "Command: `python3 scripts/mac_ops_fast_check.py`",
            f"Host: {socket.gethostname()}",
            f"Python: `{PINNED_PYTHON}`",
            f"Checked commit: `{head}`",
            f"Working tree clean when the checks ran: {'no' if dirty else 'yes'}",
            f"Run result: {result}",
            "",
            f"Wall seconds: {time.monotonic() - self.started:.0f}",
            "",
            "| Check | Command | Result | Detail | Seconds |",
            "| --- | --- | --- | --- | --- |",
        ]
        for name, command, status, detail, seconds in self.rows:
            lines.append(f"| {name} | `{command}` | {status} | {detail} | {seconds:.1f} |")
        lines += [
            "",
            "A result is `passed`, `failed` or `not run`. The checks run at once, so a",
            "failed check does not stop the others. A tool that is not on this machine",
            "is recorded as `not run` too, and leaves the run incomplete: the run is",
            "then not a pass.",
            "",
        ]
        path = ROOT / self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines))


def check_lane_selection():
    loader = SourceFileLoader("coordq_lane_check", str(ROOT / "coordinator/bin/coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)

    def issue(repo, number, priority=1, stage="todo", body=""):
        return {"repository": {"nameWithOwner": repo}, "number": number,
                "labels": [f"priority:{priority}", f"stage:{stage}"], "body": body}

    rows = [issue("a/b", 1), issue("a/b", 2, stage="started"),
            issue("a/c", 9, 2), issue("a/c", 8), issue("a/c", 7),
            issue("a/d", 1), issue("a/e", 10, body="## Blocked by\n#3"),
            issue("a/e", 11, body="## Blocked by\n#2")]
    # A stale stage:started label is a claim, not evidence: a/b#2 carries it
    # with no live thread and no open pull request, so a/b#1 is a candidate.
    selected = module.lane_candidates(rows, {"a/d"})
    assert [(r["repository"]["nameWithOwner"], r["number"]) for r in selected] == [
        ("a/b", 1), ("a/c", 7), ("a/e", 11), ("a/c", 8), ("a/e", 10), ("a/c", 9)]
    # A live lane thread still makes its repo busy.
    assert module.lane_candidates([issue("a/b", 1)], {"a/b"}) == []
    # An open, non-draft pull request that refs an open ticket makes its repo
    # busy; one that refs another number does not.
    assert module.lane_candidates([issue("a/b", 1)], set(), {"a/b": {1}}) == []
    assert module.lane_candidates([issue("a/b", 1)], set(), {"a/b": {2}})
    assert module.lane_candidates([issue("a/b", 1)], set())
    # The stale ticket is the one the refill logs, and only that one.
    assert [row["number"] for row in module.stale_started(rows, {"a/d"}, {})] == [2]
    assert module.stale_started(rows, {"a/b#2"}, {}) == []
    assert module.stale_started(rows, set(), {"a/b": {2}}) == []
    # A pull request body refs a ticket with Refs, Closes or Fixes.
    assert module.PR_REF.findall("Refs #7, closes #8 and Fixes #9") == ["7", "8", "9"]
    assert module.PR_REF.findall("refs #12") == ["12"]
    assert module.PR_REF.findall("no ticket here") == []
    config = {"repos": {"a/b": {"key": "AB"}, "a/c": {"key": "AC"}}}
    snapshots = [
        (0, '{"threads":[{"threadId":"one","title":"AB-1 build"}],"nextCursor":1}'),
        (0, '{"threads":[{"threadId":"two","clientRequestId":"gate:a/c#2:head"}]}')]
    with tempfile.TemporaryDirectory() as scratch:
        asked = []

        def threads(tool, args):
            asked.append(args)
            return snapshots[len(asked) - 1]

        with patch.object(module, "DIR", scratch), patch.object(module, "call", side_effect=threads):
            assert module.live_lane_repositories(config) == {"a/b#AB-1", "a/c#pr2"}
        # A thread that waits for an answer is still a builder in flight, so
        # the lane read asks for it: the ticket CLI counts it as live.
        assert all("waiting" in args["statuses"] for args in asked), asked
        config_path = Path(scratch) / "tickets.json"
        config_path.write_text(__import__("json").dumps(config))
        # One repo, so a ticket number names one ticket and the log line is
        # counted once.
        one_repo = Path(scratch) / "one-repo.json"
        one_repo.write_text(__import__("json").dumps({"repos": {"a/b": {"key": "AB"}}}))
        from types import SimpleNamespace
        snapshot = [[{"number": 1, "title": "busy", "labels": ["stage:started"],
                      "updated_at": "now"},
                     {"number": 2, "title": "todo", "labels": ["stage:todo"],
                      "updated_at": "now"}]]

        def gateway(pulls, calls=None):
            """The gateway answer for one pass: the issue snapshot for the
            issue read, and `pulls` for the pull request read. The pull read
            is recorded, so the check can see how it was asked for."""
            def run(argv, **kwargs):
                if "/pulls?" in argv[-1]:
                    if calls is not None:
                        calls.append((argv, kwargs))
                    body = pulls if isinstance(pulls, str) else __import__("json").dumps(pulls)
                    return SimpleNamespace(returncode=0, stdout=body)
                return SimpleNamespace(returncode=0, stdout=__import__("json").dumps(snapshot))
            return run

        def board(pulls, calls=None):
            logged = []
            with patch.object(module, "TICKETS_CONFIG", str(one_repo)), \
                    patch.object(module, "live_lane_repositories", return_value=set()), \
                    patch.object(module, "log", side_effect=logged.append), \
                    patch.object(module.gh_gateway, "run", side_effect=gateway(pulls, calls)):
                return [row["number"] for row in module.board_candidates()], logged

        # No open pull request: the stale started ticket is logged and does
        # not block its repo, and the todo ticket is the candidate.
        assert board([]) == ([2], ["refill: #1 is stage:started with no live thread or open PR"])
        # An open, non-draft pull request that refs the started ticket is
        # evidence, so nothing is logged and the repo stays busy.
        assert board([{"number": 5, "draft": False, "body": "Refs #1"}]) == ([], [])
        # A draft pull request is not a builder in flight.
        assert board([{"number": 5, "draft": True, "body": "Refs #1"}]) == (
            [2], ["refill: #1 is stage:started with no live thread or open PR"])
        # A pull request that refs a number that is not an open ticket of the
        # repo is not evidence for this repo.
        assert board([{"number": 5, "draft": False, "body": "Refs #9"}]) == (
            [2], ["refill: #1 is stage:started with no live thread or open PR"])
        # The pull read is one fresh page, so a cached or paginated read can
        # never hide a pull request that is open now.
        calls = []
        board([], calls)
        assert len(calls) == 1
        argv, kwargs = calls[0]
        assert argv[-1].endswith("/pulls?state=open&per_page=100"), argv
        assert "--paginate" not in argv and "--slurp" not in argv, argv
        assert kwargs.get("fresh") is True, kwargs
        # A pull request list that cannot be read stops the pass: a failed
        # read, a body that is not a list, a page that is not a list of pull
        # requests, and a list longer than the one page the pass may read.
        for pulls in ("not json", {}, [None], [{"number": n} for n in range(100)]):
            try:
                board(pulls)
            except (RuntimeError, ValueError):
                pass
            else:
                raise AssertionError(f"unreadable pull request snapshot accepted: {pulls!r:.40}")
        with patch.object(module, "TICKETS_CONFIG", str(one_repo)), \
                patch.object(module, "live_lane_repositories", return_value=set()), \
                patch.object(module.gh_gateway, "run", return_value=SimpleNamespace(
                    returncode=1, stdout="", stderr="boom")):
            try:
                module.board_candidates()
            except RuntimeError:
                pass
            else:
                raise AssertionError("failed pull request read accepted")
        with patch.object(module, "DIR", scratch), patch.object(module, "call", return_value=(1, "failed")):
            try:
                module.live_lane_repositories(config)
            except RuntimeError:
                pass
            else:
                raise AssertionError("failed thread snapshot accepted")
    print("PASS lane-one-active", flush=True)


def fast_core_enabled():
    """Return True unless MAC_OPS_FAST_CORE explicitly disables --core mode."""
    return os.environ.get(FAST_CORE_FLAG, "1").strip().lower() not in FAST_CORE_OFF


def fast_core(base, changes, tests, changed_python, changed_shell, run, env, proof=None, *,
              started=None, budget=FAST_CORE_BUDGET, isolation=None):
    """Run only the push-time fast core checks in parallel (no proof file written).

    Skips the full unittest/overnight-selftest isolation suite, installed selftest,
    and TLC model check, which belong to the full pre-merge check.
    """
    started = time.monotonic() if started is None else started
    deadline = started + budget
    proof = proof if proof is not None else Proof(DEFAULT_PROOF)
    ruff = ruff_command()
    changed_files = sorted(name for name in changes if (ROOT / name).is_file())
    lane = ["python3", "scripts/mac_ops_fast_check.py", "--lane-selection"]
    heavy = ["python3", "heavy.py", "--help"]
    core_env = {**env, "MAC_OPS_FAST_CHECK_CORE": "1"}

    def finding_rules():
        _remaining(deadline, 60)
        found = check_finding_rules(changed_files, base=base)
        if found:
            raise AssertionError("; ".join(found))

    def run_test_shard(index, shard):
        root_dir = isolation.make_dir(f"{isolation.CALLER}-core-s{index}-") if isolation is not None else None
        if root_dir is not None:
            base_env = {k: v for k, v in core_env.items() if k not in (isolation.ROOT_VAR, "COORD_JOURNAL_DIR", "COORDQ_DIR")}
            s_env = {**isolation.environment({**base_env, isolation.ROOT_VAR: str(root_dir)}), "MAC_OPS_FAST_CHECK_CORE": "1"}
        else:
            s_env = dict(core_env)
        try:
            result = run(["python3", "-m", "unittest", *shard], timeout=_remaining(deadline, 110), check=False,
                         capture=True, child_env=s_env)
        finally:
            if root_dir is not None:
                shutil.rmtree(root_dir, ignore_errors=True)
        output = result.stdout + result.stderr
        counts = [int(n) for n in re.findall(r"^Ran (\d+) tests? in ", output, re.MULTILINE)]
        if result.returncode != 0:
            failing = [line for line in output.splitlines() if line.startswith(("FAIL:", "ERROR:"))]
            tail = output.strip().splitlines()[-1] if output.strip() else f"exit {result.returncode}"
            raise AssertionError(f"unittest exited {result.returncode}: {' | '.join(failing[:3]) or tail}")
        if not counts or sum(counts) < 1:
            raise AssertionError("unittest ran 0 tests")
        return f"{sum(counts)} tests passed"

    checks = [
        (f"ruff {RUFF_RULES}", shlex.join(ruff), lambda: check_ruff(deadline=deadline)),
        ("mypy", shlex.join(mypy_command()), lambda: check_mypy(deadline=deadline)),
        ("finding rules", "check_finding_rules(changed files)", finding_rules),
        ("lane selection", shlex.join(lane), lambda: run(lane, timeout=_remaining(deadline, 60), capture=True, child_env=core_env)),
        ("heavy help", shlex.join(heavy), lambda: run(heavy, timeout=_remaining(deadline, 60), capture=True, child_env=core_env)),
    ]
    checks += [(f"python syntax: {name}", name, lambda name=name: (_remaining(deadline, 60), ast.parse((ROOT / name).read_bytes(), name))[1])
               for name in changed_python]
    checks += [(f"shell syntax: {name}", shlex.join(["/bin/sh", "-n", name]),
                lambda name=name: run(["/bin/sh", "-n", name], timeout=_remaining(deadline, 60), capture=True, child_env=core_env))
               for name in changed_shell]
    test_modules = [name[:-3].replace("/", ".") for name in tests if name.endswith(".py")]
    if test_modules:
        try:
            shards = [shard for shard in shard_modules(test_modules) if shard]
        except ValueError as exc:
            proof.record(("test sharding", "shard_modules", "failed", str(exc), 0.0))
            shards = []
        for index, shard in enumerate(shards, 1):
            cmd = ["python3", "-m", "unittest", *shard]
            checks.append((f"tests shard {index}/{len(shards)}", shlex.join(cmd),
                           lambda index=index, shard=shard: run_test_shard(index, shard)))
    if time.monotonic() >= deadline:
        proof.record(("wall budget", f"<= {budget:.0f}s", "failed", f"exceeded {budget:.0f}s wall budget before checks started", time.monotonic() - started))
    proof.parallel(checks, workers=min(8, max(4, len(checks))))
    elapsed = time.monotonic() - started
    if elapsed > budget:
        proof.record(("wall budget", f"<= {budget:.0f}s", "failed", f"exceeded {budget:.0f}s wall budget ({elapsed:.1f}s)", elapsed))
    for name, _, status, detail, seconds in proof.rows:
        print(f"fast-check core: {status:7} {seconds:6.1f}s {name} {detail[:120]}", flush=True)
    ok = not (proof.failed or proof.incomplete)
    print(f"fast-check core: {'passed' if ok else 'failed'} in {elapsed:.1f}s; not a full proof run", flush=True)
    return ok, proof


def main():
    started = time.monotonic()
    resolved = shutil.which(PINNED_PYTHON)
    if not resolved or not os.path.isfile(resolved) or not os.access(resolved, os.X_OK):
        print(f"fast-check: incomplete; pinned Python is unavailable: {PINNED_PYTHON}", file=sys.stderr)
        sys.exit(1)
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--quick", action="store_true",
                        help="iteration check: syntax, Ruff and the tests of touched files; writes no proof")
    parser.add_argument("--core", action="store_true",
                        help="push-time fast core check (<2m): lint, types, finding rules, syntax, smoke and sharded affected tests; writes no proof")
    parser.add_argument("--lane-selection", action="store_true")
    parser.add_argument("--proof", default=None,
                        help=f"the proof file this run writes (default: {DEFAULT_PROOF})")
    parser.add_argument("--write-ruff-baseline", action="store_true",
                        help="write the Ruff baseline file and stop")
    args = parser.parse_args()
    if args.core:
        for flag, active in (("--quick", args.quick), ("--proof", args.proof is not None),
                             ("--lane-selection", args.lane_selection), ("--write-ruff-baseline", args.write_ruff_baseline)):
            if active:
                parser.error(f"--core cannot be combined with {flag}")
    if args.write_ruff_baseline:
        write_baseline(ruff_counts())
        print(f"fast-check: wrote {RUFF_BASELINE}", flush=True)
        return
    if args.lane_selection:
        check_lane_selection()
        return
    base = git("merge-base", "origin/main", "HEAD").decode().strip()
    changes = set(os.fsdecode(p) for p in git("diff", "--name-only", "--no-renames", "-z", base).split(b"\0") if p)
    untracked = set(os.fsdecode(p) for p in git("ls-files", "--others", "--exclude-standard", "-z").split(b"\0") if p)
    changes.update(untracked)
    tracked = set(os.fsdecode(p) for p in git("ls-files", "-z").split(b"\0") if p)
    python_files = sorted(ROOT / name for name in tracked | untracked if name.endswith(".py") and (ROOT / name).is_file())
    modules = {module_name(path): path for path in python_files}
    dependencies = {name: imports(path) for name, path in modules.items()}
    affected = {module_name(ROOT / name) for name in changes if name.endswith(".py")}
    loaded = [Path(name).name for name in LOADED_SCRIPTS if name in changes]
    affected |= {name for name, path in modules.items()
                 if path.parent == ROOT / "tests"
                 and any(f'"{script}"' in path.read_text() for script in loaded)}
    while True:
        new = affected | {name for name, deps in dependencies.items() if any(dep == changed or dep.startswith(changed + ".") for dep in deps for changed in affected)}
        if new == affected:
            break
        affected = new
    tests = sorted(str(path.relative_to(ROOT)) for name, path in modules.items() if name in affected and path.parent == ROOT / "tests" and path.name.startswith("test_") and path.name.endswith(".py"))
    changed_python = sorted(name for name in changes if name.endswith(".py") and (ROOT / name).is_file())
    changed_python = sorted(
        set(changed_python)
        | {name for name in SUFFIXLESS_PYTHON if name in changes}
    )
    changed_shell = sorted(name for name in changes if name.endswith(".sh") and (ROOT / name).is_file())
    print(f"fast-check: base={base}", flush=True)
    print(f"fast-check: changed={sorted(changes)}", flush=True)
    print(f"fast-check: Python syntax={changed_python}; shell syntax={changed_shell}; tests={tests}", flush=True)
    if args.plan:
        return
    isolation = load_isolation()
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
           **isolation.environment(),
           "COORD_JOURNAL_DIR": isolation.make_dir("check-journal-"),
           "COORDQ_DIR": isolation.make_dir("check-queue-")}
    # The suites that prove the entry points install the isolation run under
    # this environment instead: it carries no fake `gh` on PATH and no temp
    # log path, so an entry point that lost its installer is not covered for
    # by this side.
    entry_env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
                 "COORD_JOURNAL_DIR": env["COORD_JOURNAL_DIR"],
                 "COORDQ_DIR": env["COORDQ_DIR"]}
    proof_target = args.proof or DEFAULT_PROOF
    proof = Proof(proof_target)
    head = git("rev-parse", "HEAD").decode().strip()
    dirty = [line for line in git("status", "--porcelain", "--untracked-files=all").decode().splitlines()
             if line[3:].strip() != proof_target]

    def run(command, cwd=ROOT, timeout=None, check=True, capture=False, child_env=None):
        # `timeout` is ignored: no time caps; only a stall (no CPU, no output for STALL_SECONDS) stops a check.
        actual = [PINNED_PYTHON if part == "python3" else part for part in command]
        if not capture:
            return subprocess.run(actual, cwd=cwd, env=child_env or env, check=check, timeout=None,
                                  stdin=subprocess.DEVNULL)
        res = _run_until_stalled(actual, cwd=cwd, env=child_env or env, capture=capture)
        if check and res.returncode != 0:
            raise subprocess.CalledProcessError(res.returncode, actual, res.stdout, res.stderr)
        return res

    ruff = ruff_command()
    if args.quick:
        # Iteration only: the full check runs once before the pull request.
        quick = [(f"ruff {RUFF_RULES}", shlex.join(ruff), check_ruff)]
        quick += [(f"python syntax: {name}", name, lambda name=name: ast.parse((ROOT / name).read_bytes(), name))
                  for name in changed_python]
        quick_env = {**env, "MAC_OPS_FAST_CHECK_QUICK": "1"}
        quick += [(f"tests: {name}", name, lambda name=name: run(["python3", "-m", "unittest", name[:-3].replace("/", ".")],
                                                               child_env=quick_env))
                  for name in tests]
        proof.parallel(quick)
        for name, _, status, detail, seconds in proof.rows:
            print(f"fast-check quick: {status:7} {seconds:6.1f}s {name} {detail[:120]}", flush=True)
        ok = not (proof.failed or proof.incomplete)
        print(f"fast-check quick: {'passed' if ok else 'failed'} in {time.monotonic() - proof.started:.0f}s; not a proof run", flush=True)
        sys.exit(0 if ok else 1)

    def core_run(command, cwd=ROOT, timeout=300, check=True, capture=False, child_env=None):
        actual = [PINNED_PYTHON if part == "python3" else part for part in command]
        res = _run_bounded(actual, cwd=cwd, env=child_env or env, timeout=timeout)
        if check and res.returncode != 0:
            raise subprocess.CalledProcessError(res.returncode, actual, res.stdout, res.stderr)
        return res

    if args.core:
        if fast_core_enabled():
            ok, _ = fast_core(base, changes, tests, changed_python, changed_shell, core_run, env, proof,
                              started=started, isolation=isolation)
            sys.exit(0 if ok else 1)
        env["MAC_OPS_FAST_CHECK_CORE"] = "1"
        entry_env["MAC_OPS_FAST_CHECK_CORE"] = "1"
        print(f"fast-check core: disabled via {FAST_CORE_FLAG}; running full check", flush=True)

    def installed():
        ok, detail = installed_selftest(ROOT)
        if not ok:
            raise AssertionError(detail)
        return detail

    changed_files = sorted(name for name in changes if (ROOT / name).is_file())

    def finding_rules():
        found = check_finding_rules(changed_files, base=base)
        if found:
            raise AssertionError("; ".join(found))

    scratch = isolation.make_dir("heavy-queue-tlc-")
    model_dir = ROOT / "formal" / "heavy-queue"
    java = os.environ.get("MAC_OPS_JAVA_BIN", "/opt/homebrew/opt/openjdk@17/bin/java" if Path("/opt/homebrew/opt/openjdk@17/bin/java").is_file() else "java")
    jar = os.environ.get("MAC_OPS_TLA_JAR", str(Path.home() / "Code/llmwiki/runtime/tla/tla2tools.jar"))
    tlc_command = [java, "-Xmx128m", f"-Djava.io.tmpdir={scratch}", "-cp", jar,
                   "tlc2.TLC", "-workers", "1", "-noGenerateSpecTE",
                   "-metadir", str(scratch / "states"), "-config", "HeavyQueue.cfg",
                   "HeavyQueue.tla"]

    def tlc():
        for name in ("HeavyQueue.tla", "HeavyQueue.cfg"):
            shutil.copyfile(model_dir / name, scratch / name)
        run(tlc_command, cwd=scratch, timeout=55)

    lane = ["python3", "scripts/mac_ops_fast_check.py", "--lane-selection"]
    selftest = ["python3", "coordinator/overnight/overnight", "selftest"]
    heavy = ["python3", "heavy.py", "--help"]
    # Every check is independent, so they run at once. The full unittest suite
    # and the overnight selftest run once, inside the isolation check; the
    # tests of touched files are part of that suite and are not run again.
    proof.parallel([
        ("test isolation: unittest + overnight selftest, no live gh call or log row",
         "python3 -m unittest; " + shlex.join(selftest),
         lambda: check_isolation(run, isolation, entry_env)),
        ("lane selection", shlex.join(lane), lambda: run(lane, timeout=120)),
        ("installed selftest", "installed_selftest(ROOT)", installed),
        (f"ruff {RUFF_RULES}", shlex.join(ruff), check_ruff),
        ("mypy", shlex.join(mypy_command()), check_mypy),
        ("finding rules", "check_finding_rules(changed files)", finding_rules),
        ("TLC heavy queue model", shlex.join(tlc_command), tlc),
        ("heavy help", shlex.join(heavy), lambda: run(heavy, timeout=120)),
    ])
    for name in changed_python:
        command = ["python3", "-c",
                   "import ast,sys;[ast.parse(open(f,'rb').read(),f) for f in sys.argv[1:]]", name]
        proof.check(f"python syntax: {name}", shlex.join(command),
                    lambda command=command: run(command, timeout=120))
    for name in changed_shell:
        command = ["/bin/sh", "-n", name]
        proof.check(f"shell syntax: {name}", shlex.join(command),
                    lambda command=command: run(command, timeout=120))
    if not args.core:
        proof.write(head, bool(dirty))
    if proof.failed:
        print(f"fast-check: failed; the proof file is {proof_target}" if not args.core else "fast-check: failed (core fallback)", flush=True)
        sys.exit(1)
    if proof.incomplete:
        print(f"fast-check: incomplete; a check did not run and the proof file is {proof_target}" if not args.core else "fast-check: incomplete (core fallback)",
              flush=True)
        sys.exit(1)
    print("fast-check: passed; selected checks are not the full suite", flush=True)


if __name__ == "__main__":
    main()
