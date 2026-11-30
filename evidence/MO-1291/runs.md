# Proof runs for #1291

Proof command (ticket): `bash coordinator/overnight/selftest.py || python3 coordinator/overnight/selftest.py`
Repo check: `python3 scripts/mac_ops_fast_check.py`, recorded in `evidence/MO-1291/check-proof.md`.

The brief proof is `evidence/MO-1291/brief_proof.py`. It runs against whichever checkout it sits
in, so the same file gives the red run on `origin/main` and the green run on the branch.

## Red: origin/main, detached worktree at 289e1600

```
$ python3 evidence/MO-1291/brief_proof.py
FAIL gate brief (lane mode)

FAIL reviewer gate brief

FAIL build brief

FAIL ticket cutter

exit=1
```

`Be empirical` is missing from every brief, which is the expected red signature in the ticket.

## Green: branch head

```
$ python3 evidence/MO-1291/brief_proof.py
PASS gate brief (lane mode)
  Be empirical. Prove every claim by running it on the exact head. Each CHECK and PROVIDES line and each finding quotes the command you ran and the lines of output that show the result. A claim you did ...
PASS reviewer gate brief
  Be empirical. Prove every claim by running it on the exact head. Each CHECK and PROVIDES line and each finding quotes the command you ran and the lines of output that show the result. A claim you did ...
PASS build brief
  Be empirical. Prove every claim by running it. The PR body quotes each proof command and its output lines for the exact head. Anything you did not run is marked UNVERIFIED, never stated as done.
PASS ticket cutter
  Read a recent mac-ops ticket for the shape ... Add a `Proof command:` line, and in Acceptance and proof make every acceptance line name the command that proves it.
exit=0
```

## Live issue and live pull request

`brief_proof.py` above is the isolated red/green check: it passes a fixed ticket dict and a fixed
head, so it gives the same answer in any checkout. The print below is the live run, using the
functions the two printers call: `ticket.fetch_issue` then `ticket.parse_ticket` then
`ticket.resolve_models` then `ticket.assemble_brief` for the build brief, and `ticket.gate_brief`
for the gate brief, on the real issue #1291 and the real open pull request alpha-agent#436.

```
$ python3 - <<'PY'
import importlib.machinery, sys
sys.path.insert(0,'coordinator/bin')
ticket = importlib.machinery.SourceFileLoader('ticket','coordinator/bin/ticket').load_module()
cfg = ticket.load_config()
repo = 'shyamsivakumar/mac-ops'
issue = ticket.fetch_issue(repo, 1291)
t = ticket.parse_ticket(cfg, repo, issue)
b, r = ticket.resolve_models(cfg, t)
t['builderAlias'], t['reviewerAlias'], t['builderSelection'] = b['id'], r['id'], b['selection']
brief = ticket.assemble_brief(cfg, t, 'ticket:shyamsivakumar/mac-ops#1291:a1', issue)
print("BUILD BRIEF rule line:", next(l for l in brief.splitlines() if l.startswith("Be empirical")))
gate = ticket.gate_brief('shyamsivakumar/alpha-agent', {"key": "AA"}, 438, 436, "d245d78193686dab60a6ef6e5bc32e93c1cb2934", "main", False, False)
lines = gate.splitlines()
print("GATE BRIEF rule line:", next(l for l in lines if l.startswith("Be empirical")))
print("GATE BRIEF last line:", lines[-1][:80])
PY
BUILD BRIEF rule line: Be empirical. Prove every claim by running it. The PR body quotes each proof command and its output lines for the exact head. Anything you did not run is marked UNVERIFIED, never stated as done.
GATE BRIEF rule line: Be empirical. Prove every claim by running it on the exact head. Each CHECK and PROVIDES line and each finding quotes the command you ran and the lines of output that show the result. A claim you did not run is marked UNVERIFIED. A finding without run evidence cannot be graded major.
GATE BRIEF last line: Never call emp. Never print secrets.
```

The head `d245d78193686dab60a6ef6e5bc32e93c1cb2934` is alpha-agent#436's head as read with
`gh pr view 436 -R shyamsivakumar/alpha-agent --json state,isDraft,headRefOid` (OPEN, not a draft).

The gate brief still ends on the same CHECK and VERDICT contract; no key, route or merge text moved.

## Brief print path: nearest equivalent

`python3 coordinator/bin/ticket start shyamsivakumar/mac-ops#1291 --print-brief` cannot print a
brief today, on `origin/main` too:

```
$ python3 coordinator/bin/ticket start shyamsivakumar/mac-ops#1291 --print-brief
  File ".../coordinator/bin/ticket", line 1532, in brief_reviewer
    return t["reviewerAlias"]
KeyError: 'reviewerAlias'
```

That is pre-existing: on a refused start the command rebuilds the ticket with `parse_ticket`, which
does not set `reviewerAlias`, so the print exits with a traceback. `ticket start shyamsivakumar/alpha-agent#438
--print-brief` refuses because alpha-agent is not in the repo's `coordinator/config/tickets.json`.
No ticket in any configured repo is startable right now (`stage:todo` lists are empty), and no
mac-ops pull request is open, so the CLI gate printer has nothing to build either. The nearest
equivalent is the pair of live prints above: the same functions the two printers call, with the
real issue and the real pull request head.
