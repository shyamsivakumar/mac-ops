#!/usr/bin/env python3
"""Replay 2026-12-04 local traces through daily3.run_daily_learner + real `ticket open`."""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
sys.path.insert(0, str(ROOT / "coordinator/evals/hillclimb"))
import build_labels as B
import daily3

DAY = "2026-12-04"
EV = ROOT / "evidence/MO-1911"

FAKE_GH = """#!{py}
import json, os, sys
from pathlib import Path

state_path = Path(os.environ["REPLAY_GH_STATE"])
issues = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else []
args = sys.argv[1:]
if len(args) >= 2 and args[0] == "api" and "rate_limit" in args[1]:
    print(json.dumps({"resources": {"core": {"remaining": 5000, "limit": 5000, "reset": 9999999999}}}))
    sys.exit(0)
if len(args) >= 2 and args[0] == "api" and "/issues" in args[1]:
    print(json.dumps(issues if "page=1" in args[1] or "page=" not in args[1] else []))
    sys.exit(0)
if len(args) >= 2 and args[0] == "issue" and args[1] == "create":
    title = args[args.index("--title") + 1]
    body = args[args.index("--body") + 1]
    labels = args[args.index("--label") + 1] if "--label" in args else ""
    num = len(issues) + 1
    issues.append({"number": num, "title": title, "body": body, "labels": labels})
    state_path.write_text(json.dumps(issues, indent=2), encoding="utf-8")
    print(f"https://replay.local/shyamsivakumar/mac-ops/issues/{num}")
    sys.exit(0)
print(f"unexpected gh invocation: {args}", file=sys.stderr)
sys.exit(2)
"""


def _make_local_main(tmp: Path) -> Path:
    bare = tmp / "origin.git"
    work = tmp / "repo"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "checkout", "-b", "main"], check=True, capture_output=True)
    (work / "README.md").write_text("replay sandbox\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "README.md"], check=True, capture_output=True)
    env = {**os.environ, "GIT_AUTHOR_NAME": "replay", "GIT_AUTHOR_EMAIL": "replay@local",
           "GIT_COMMITTER_NAME": "replay", "GIT_COMMITTER_EMAIL": "replay@local"}
    subprocess.run(["git", "-C", str(work), "commit", "-m", "init"], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(work), "push", "-u", "origin", "main"], check=True, capture_output=True)
    return work


def _load_v2_rows():
    spec = importlib.util.spec_from_file_location("replay_v2", EV / "replay-2026-12-04.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.load_real_rows()


def main():
    rows, unreadable = _load_v2_rows()
    with tempfile.TemporaryDirectory(prefix="mo1911-replay-v3-") as td:
        tmp = Path(td)
        repo_dir = _make_local_main(tmp)
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        gh_path = bin_dir / "gh"
        gh_path.write_text(FAKE_GH.replace("{py}", sys.executable), encoding="utf-8")
        gh_path.chmod(gh_path.stat().st_mode | stat.S_IXUSR)
        state_path = tmp / "gh_issues.json"
        cache_dir = tmp / "ticket_cache"
        journal_dir = tmp / "journal"
        ledger_path = tmp / "filing-receipt-2026-12-04.jsonl"
        report_path = tmp / "morning-report-2026-12-04-v3.md"

        env_updates = {
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "REPLAY_GH_STATE": str(state_path),
            "TICKET_CACHE": str(cache_dir),
            "COORD_JOURNAL_DIR": str(journal_dir),
            "COORDQ_TICKETS_CONFIG": str(ROOT / "coordinator/config/tickets.json"),
        }
        old_env = {k: os.environ.get(k) for k in env_updates}
        old_collect = daily3.collect_day_traces
        try:
            os.environ.update(env_updates)
            daily3.collect_day_traces = lambda day, *, sources=None: (rows, list(unreadable))
            # Pass 1: file every enforceable lesson through real `coordinator/bin/ticket open` (opener=None)
            rc1, report1, lessons1, filed1 = daily3.run_daily_learner(
                DAY, report_path=report_path, ledger_path=ledger_path,
                opener=None, config={}, repo_dir=repo_dir,
            )
            # Pass 2: retry on the same ledger must file ZERO duplicate tickets
            rc2, _, _, filed2 = daily3.run_daily_learner(
                DAY, report_path=tmp / "retry-report.md", ledger_path=ledger_path,
                opener=None, config={}, repo_dir=repo_dir,
            )
        finally:
            daily3.collect_day_traces = old_collect
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        enforceable = [x for x in lessons1 if x.get("enforceable")]
        created = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else []
        assert rc1 == 0, f"pass 1 failed with rc={rc1}\n{report1}"
        assert rc2 == 0 and filed2 == [], f"retry created duplicates: rc2={rc2}, filed2={filed2}"
        assert len(filed1) == len(enforceable) == len(created), (
            f"mismatch: filed={len(filed1)} enforceable={len(enforceable)} created={len(created)}"
        )
        assert not B.PRIVATE.search(report1), "secret leaked into report"
        receipt_text = ledger_path.read_text(encoding="utf-8")
        assert not B.PRIVATE.search(receipt_text), "secret leaked into filing receipt"
        (EV / "morning-report-2026-12-04-v3.md").write_text(report1, encoding="utf-8")
        (EV / "filing-receipt-2026-12-04.jsonl").write_text(receipt_text, encoding="utf-8")
        print(
            f"replayed={len(rows)} lessons={len(lessons1)} enforceable={len(enforceable)} "
            f"filed_pass1={len(filed1)} filed_retry={len(filed2)} created_via_ticket_open={len(created)} "
            f"unreadable={len(unreadable)}"
        )


if __name__ == "__main__":
    main()
