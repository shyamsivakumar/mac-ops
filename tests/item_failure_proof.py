"""Run the lane driver offline with executable command fixtures."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1] / "coordinator/overnight/lane_driver.py"
REPOS = ["shyamsivakumar/mac-ops", "shyamsivakumar/strategy-replay-workbench",
         "shyamsivakumar/fantasy-football-toolkit", "shyamsivakumar/catalouge"]


def main():
    with tempfile.TemporaryDirectory(prefix="lane-item-proof-") as directory:
        root = Path(directory)
        home = root / "home"
        commands = root / "bin"
        commands.mkdir()
        coordinator = home / "Code/coordinator"
        (coordinator / "loop").mkdir(parents=True)
        (coordinator / "queue").mkdir()
        (home / ".coordinator").mkdir()
        (home / ".coordinator/tickets.json").write_text(json.dumps({
            "repos": {repo: {"key": str(i), "projectId": repo}
                      for i, repo in enumerate(REPOS)}}))
        (coordinator / "decisions.json").write_text('{"items":[]}')
        receipts = {f"ticket:{repo}#{n}:a1": f"builder-{repo}#{n}"
                    for repo in REPOS for n in ([90001, 90002] if repo.endswith("/mac-ops") else [90003])}
        (coordinator / "queue/dispatch-receipts.json").write_text(json.dumps(receipts))
        executable = r"""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
name = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["PROOF_COMMAND_LOG"], "a") as log:
    log.write(json.dumps([name] + args) + "\n")
if name == "gh" and args == ["api", "rate_limit"]:
    if os.environ.get("PROOF_EXHAUST_AFTER") == "1" and Path(os.environ["PROOF_EXHAUST_MARKER"]).exists():
        print(json.dumps({"resources": {k: {"remaining": 0} for k in ("core", "graphql")}}))
    else:
        print(json.dumps({"resources": {k: {"remaining": 9000} for k in ("core", "graphql")}}))
elif name == "gh" and args[:2] == ["pr", "list"]:
    if "--state" in args and args[args.index("--state") + 1] == "merged":
        print("[]")
    else:
        repo = args[args.index("-R") + 1]
        numbers = [90001, 90002] if repo.endswith("/mac-ops") else [90003]
        rollup = [{"context": "srw/agent-check", "state": "FAILURE"}] if repo.endswith("/strategy-replay-workbench") else []
        print(json.dumps([{"number": n, "state": "OPEN", "isDraft": False,
                          "headRefOid": "a" * 40, "headRefName": f"fix-{n}", "baseRefName": "main",
                          "body": f"Refs #{n}", "statusCheckRollup": rollup,
                          "mergeable": "MERGEABLE"} for n in numbers]))
elif name == "gh" and args[:2] == ["issue", "list"]:
    repo = args[args.index("-R") + 1]
    numbers = [90001, 90002] if repo.endswith("/mac-ops") else [90003]
    print(json.dumps([{"number": n, "title": f"T-{n}", "labels": [], "state": "OPEN"} for n in numbers]))
elif name == "ticket" and args[:1] == ["list"]:
    print('{"issues":[]}')
elif name == "t3mcp" and args[:2] == ["call", "t3_thread_read"]:
    tid = json.loads(args[2]).get("threadId", "")
    if tid.endswith("#90001") or os.environ.get("PROOF_ALL_FAIL") == "1":
        print("planted thread refusal")
        sys.exit(2)
    if os.environ.get("PROOF_EXHAUST_AFTER") == "1" and tid.endswith("#90002"):
        Path(os.environ["PROOF_EXHAUST_MARKER"]).write_text("exhausted")
    print(json.dumps({"thread": {"threadId": tid, "status": "completed", "sendable": True, "canSend": True}}))
elif name == "t3mcp":
    if os.environ.get("PROOF_EXHAUST_AFTER") == "1" and len(args) > 2 and "catalouge" in args[2] and '"preparing"' in args[2]:
        deadline = time.monotonic() + 5.0
        while not Path(os.environ["PROOF_EXHAUST_MARKER"]).exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    print('{"threads":[]}')
elif name == "git":
    sys.exit(0)
else:
    sys.exit("unexpected command: " + repr([name] + args))
"""
        for name in ("gh", "ticket", "t3mcp", "git"):
            path = commands / name
            path.write_text(executable)
            path.chmod(0o755)
        # Relocate hardcoded filesystem paths only; retain every driver function.
        driver = root / "driver.py"
        driver.write_text(SOURCE.read_text().replace("/Users/shyamsivakumar", str(home))
                          + "\nDRY = True\nmain()\n")
        log = root / "commands.jsonl"
        marker = root / "exhausted"
        env = dict(os.environ, HOME=str(home),
                   PATH=str(commands) + os.pathsep + os.environ["PATH"],
                   PYTHONPATH=str(SOURCE.parent) + os.pathsep + str(SOURCE.parents[1] / "bin"),
                   COORD_JOURNAL_DIR=str(coordinator / "journal"),
                   COORDQ_DIR=str(coordinator / "queue"),
                   COORDQ_TICKETS_CONFIG=str(home / ".coordinator/tickets.json"),
                   ORB_DISPATCH="0", RUNNER_PORT="",
                   PROOF_COMMAND_LOG=str(log), PROOF_EXHAUST_MARKER=str(marker))
        cases = (("one item fails", False, False),
                 ("all items fail", True, False),
                 ("the API budget stops after an item failed", False, True))
        for label, all_fail, exhaust in cases:
            log.write_text("")
            marker.unlink(missing_ok=True)
            result = subprocess.run([sys.executable, str(driver)], env=dict(
                env, PROOF_ALL_FAIL="1" if all_fail else "0",
                PROOF_EXHAUST_AFTER="1" if exhaust else "0"),
                capture_output=True, text=True, timeout=60)
            print("CASE", label)
            print(result.stdout, end="")
            assert result.returncode != 0, result.stderr
            expected = 5 if all_fail else 1
            assert f"lane pass completed with {expected} item failures" in result.stderr
            errors = [line for line in result.stdout.splitlines() if line.startswith("ITEM ERROR")]
            assert len(errors) == expected, (len(errors), result.stdout, result.stderr)
            first = next(e for e in errors if f"repo={REPOS[0]}" in e and "item=90001" in e)
            assert f"repo={REPOS[0]}" in first, first
            assert "item=90001" in first, first
            assert "exit=2" in first, first
            assert "output='planted thread refusal'" in first, first
            assert "t3mcp call t3_thread_read" in first, first
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            reads = [json.loads(call[3])["threadId"] for call in calls if call[:3] == ["t3mcp", "call", "t3_thread_read"]]
            assert reads.index("builder-" + REPOS[0] + "#90001") < reads.index("builder-" + REPOS[0] + "#90002")
            assert "Concerning" not in log.read_text()
            assert "ITEM SUMMARY failures=" + str(expected) in result.stdout
            assert not (coordinator / "loop/lanes-ledger.json").exists()
            if exhaust:
                assert "API BUDGET" in result.stdout, result.stdout
                assert "builder-" + REPOS[-1] + "#90003" not in reads, reads
            else:
                assert "builder-" + REPOS[-1] + "#90003" in reads
            print("PASS: " + label + "; nonzero health; Concerning untouched")
    print("PASS: temporary plant and sandbox removed")


if __name__ == "__main__":
    main()
