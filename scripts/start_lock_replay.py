import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator" / "bin"))
from pr_refs import pr_ticket_refs
REPO = "shyamsivakumar/mac-ops"
OVERNIGHT = "coordinator/overnight/overnight"
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "GIT_CONFIG_GLOBAL": "/dev/null",
       "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1"}
GIT = ("git", "-c", "user.name=Start lock replay", "-c", "user.email=replay@example.invalid")

def run(root, *args, env=ENV, check=True, timeout=90):
    return subprocess.run(args, cwd=root, env=env, capture_output=True, text=True,
                          errors="replace", timeout=timeout, check=check)

def refusals(files, until):
    rows = []
    for path in files:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
                if (row["repo"], row["event"]) != (REPO, "start_deferred") or not 0 <= row["ts"] < until:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            hits = data.get("overlaps") if isinstance(data := row.get("data"), dict) else None
            refs = {hit.get("ref") if isinstance(hit, dict) and type(hit.get("ref")) is int else None
                    for hit in hits} if isinstance(hits, list) else set()
            ticket = row.get("ticket")
            rows.append((row["ts"], ticket if type(ticket) is int else None, sorted(refs or {None}, key=lambda ref: ref or 0)))
    return sorted(rows, key=lambda row: row[0])[-50:]

def landings(root):
    issues, pulls = defaultdict(list), {}
    log = run(root, *GIT, "log", "--first-parent", "-z", "--format=%H%x1f%P%x1f%s%x1f%b").stdout
    for order, entry in enumerate(log.rstrip("\0").split("\0")):
        sha, parents, title, body = entry.split("\x1f", 3)
        if parents and (match := re.search(r"^Merge pull request #([1-9]\d*)(?: |$)|\(#([1-9]\d*)\)$", title)):
            landing = (order, int(match[1] or match[2]), sha, parents.split()[0])
            pulls[landing[1]] = landing
            refs = "\n".join(line for line in body.splitlines() if line.lstrip().lower().startswith("refs "))
            source_title = body.partition("\n")[0] if match[1] else title
            for issue in pr_ticket_refs(source_title, refs, REPO):
                issues[int(issue)].append(landing)
    return log.split("\x1f", 1)[0], {**{n: refs[0] for n, refs in issues.items() if len(refs) == 1}, **pulls}

class IncompleteTest(ValueError):
    pass

def test_tree(root, tree):
    run(root, *GIT, "reset", "--hard", tree)
    run(root, *GIT, "clean", "-ffdx")
    with tempfile.TemporaryDirectory(dir=root.parent) as trial:
        env = {**ENV, "HOME": tempfile.mkdtemp(dir=trial), "TMPDIR": trial, "PYTHONDONTWRITEBYTECODE": "1"}
        profile = f'''(version 1)(allow default)(deny network*)
          (deny file-write* (require-not (require-any
            (subpath {json.dumps(str(root.parent))}) (literal "/dev/null"))))
          (deny file-read-data (subpath {json.dumps(str(Path.home()))}) (regex #"/[.]env([.]|$)"))'''
        sandbox = ("/usr/bin/sandbox-exec", "-p", profile, "/usr/bin/python3")
        result = run(root, *sandbox, "-m", "unittest", "discover", "-t", ".", "-s", "tests", env=env, check=False, timeout=1200)
        if result.returncode not in (0, 1) or not re.search(r"(?m)^Ran [1-9]\d* tests? in .+\n\n(?:OK|FAILED)", result.stderr):
            raise IncompleteTest("unittest incomplete")
        if result.returncode:
            return "unittest"

        if not (root / OVERNIGHT).is_file():
            if run(root, *GIT, "ls-tree", "HEAD^", "--", OVERNIGHT).stdout.strip():
                raise IncompleteTest("overnight selftest incomplete")
            return None
        result = run(root, *sandbox, OVERNIGHT, "selftest", env=env, check=False, timeout=1200)
        statuses = set(re.findall(r"(?m)^(PASS|FAIL) [\w-]+(?:$|:)", result.stdout))
        if re.search(r"(?m)^(?:PASS|FAIL)\b(?! [\w-]+(?:$|:))", result.stdout) or not statuses or result.returncode != int("FAIL" in statuses):
            raise IncompleteTest("overnight selftest incomplete")
        return "overnight selftest" if result.returncode else None

def transplant(root, patch, onto, base):
    merge = run(root, *GIT, "merge-tree", "--write-tree", "--no-messages",
                f"--merge-base={patch[3]}", onto, patch[2], check=False)
    if merge.returncode == 1:
        return None
    merge.check_returncode()
    return run(root, *GIT, "commit-tree", merge.stdout.strip(), "-p", base, "-m", "Replay").stdout.strip()

def replay(root, refused, blocker):
    if not refused or not blocker or refused == blocker:
        return "unknown: missing, ambiguous or shared landing"
    base = max(refused, blocker)[3]
    try:
        own, other = (transplant(root, patch, base, base) for patch in (refused, blocker))
        if not own or not other:
            return "unknown: individual patch does not apply"
        combined = transplant(root, refused, other, base)
        if not combined:
            return "conflict: Git"
        run(root, *GIT, "update-ref", "refs/remotes/origin/main", base)
        if not (failure := test_tree(root, combined)):
            return "none"
        if control := test_tree(root, own) or test_tree(root, other):
            return f"unknown: {control} control failed"
        return f"conflict: {failure}"
    except subprocess.TimeoutExpired:
        return "unknown: Git or test timed out"
    except IncompleteTest as exc:
        return f"unknown: {exc}"
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unknown: Git or test unavailable"

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Replay the last 50 recorded mac-ops start deferrals.")
    parser.add_argument("checkout", type=Path)
    parser.add_argument("journal", nargs="+", type=Path)
    parser.add_argument("--main", default="refs/remotes/origin/main")
    parser.add_argument("--until", type=int, default=float("inf"), help="exclusive UTC epoch cutoff")
    args = parser.parse_args()
    try:
        rows = refusals(sorted(set(args.journal)), args.until)
        with tempfile.TemporaryDirectory(prefix="start-lock-", dir="/tmp") as tmp:
            root = Path(tmp).resolve() / "repo"
            run(root.parent, *GIT, "clone", "--no-local", "--template=", f"--revision={args.main}", args.checkout.resolve(), root)
            sha, merged = landings(root)
            pairs = dict.fromkeys((ticket, blocker) for _, ticket, refs in rows for blocker in refs)
            results = {(ticket, blocker): replay(root, merged.get(ticket), merged.get(blocker)) for ticket, blocker in pairs}
        outcomes = ("none", "unknown", "conflict")
        counts = Counter(max((results[ticket, ref].split(":")[0] for ref in refs), key=outcomes.index)
                         for _, ticket, refs in rows)
        known = counts["conflict"] + counts["none"]
        evidence = [[*pair, *(merged.get(ref) for ref in pair), result] for pair, result in results.items()]
        metrics = {"main": sha, "attempts": len(rows), "outcomes": counts, "rate": counts["conflict"] / known if known else None}
        print(json.dumps({"version": 1, "checks": {"events": rows, "pairs": evidence}, "metrics": metrics}))
    except (OSError, ValueError, subprocess.SubprocessError):
        parser.exit(1, "start-lock replay: journal or Git input unreadable\n")
