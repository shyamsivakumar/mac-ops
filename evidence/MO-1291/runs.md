# Proof runs for #1291

Proof command (ticket): `bash coordinator/overnight/selftest.py || python3 coordinator/overnight/selftest.py`
Repo check: `python3 scripts/mac_ops_fast_check.py`, recorded in `evidence/MO-1291/check-proof.md`.

The brief proof is `evidence/MO-1291/brief_proof.py`. It runs against whichever checkout it sits
in, so the same file gives the red run on `origin/main` and the green run on the branch.

## Why the branch now carries one brief, not four

`#1297` (Refs #1292, merged to `origin/main` as `dd8f2336`) landed the same empirical rule for the
gate side while this branch was open: `gate_bar.py` `_MERGE_BAR` holds the rule, and `GATE_BAR`
carries it into both gate briefs, and the ticket cutter text in `lane_briefs.py:33` now names the
command for each acceptance check. The rebase onto `origin/main` therefore drops this branch's own
copies of those two edits; keeping them would have printed the rule twice in the gate brief. What
`origin/main` still lacked, and this branch adds, is the rule in the **build brief**
(`ticket` `brief_prefix()`).

## Red: origin/main, detached worktree at dd8f2336

```
$ python3 evidence/MO-1291/brief_proof.py
PASS gate brief (lane mode)
  Empirical proof (Shyam, 2026-11-30): be empirical, prove it empirically. Each acceptance check and each behavior claim (what the code now does) needs proof from a real run: the command and its output,
PASS reviewer gate brief
  Empirical proof (Shyam, 2026-11-30): be empirical, prove it empirically. Each acceptance check and each behavior claim (what the code now does) needs proof from a real run: the command and its output,
FAIL build brief

PASS ticket cutter
  Read a recent mac-ops ticket for the shape (for example `gh issue view 810 -R shyamsivakumar/mac-ops`) and fill every template section: Goal and why, Context, Scope and non-goals, Design fit, Blocked
PASS gate brief carries the rule once (found 1)
exit=1
```

The one red line is the gap this ticket still owns: the build brief says nothing about being
empirical, so a builder can report claims nobody ran.

## Green: branch head

```
$ python3 evidence/MO-1291/brief_proof.py
PASS gate brief (lane mode)
PASS reviewer gate brief
PASS build brief
  Be empirical. Prove every claim by running it. The PR body quotes each proof command and its output lines for the exact head. Anything you did not run is marked UNVERIFIED, never stated as done.
PASS ticket cutter
PASS gate brief carries the rule once (found 1)
exit=0
```

(The two-space detail lines after each PASS are the matched brief line, shown in full in the live
print below; they are elided here.)

The last check is a guard against exactly the duplication the rebase avoided: the gate brief would
carry the rule twice if this branch kept its own gate copy next to `GATE_BAR`.

## Live brief prints

`brief_proof.py` passes a fixed ticket dict, so it gives the same answer in any checkout. The print
below is the live path, on the real issue #1291 and the real open pull request alpha-agent#435
(`gh pr view 435 -R shyamsivakumar/alpha-agent --json state,isDraft,headRefOid`: OPEN, not a draft,
head `977e69d9`).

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
gate = ticket.gate_brief('shyamsivakumar/alpha-agent', {"key": "AA"}, 435, 435, "977e69d97b4c5b343031cd57dea5aaaf9ded8c6d", "main", False, False)
lines = gate.splitlines()
print("GATE BRIEF rule line:", next(l for l in lines if l.startswith("Empirical proof")))
print("GATE BRIEF rule copies:", gate.lower().count("be empirical"))
print("GATE BRIEF last line:", lines[-1][:80])
PY
BUILD BRIEF rule line: Be empirical. Prove every claim by running it. The PR body quotes each proof command and its output lines for the exact head. Anything you did not run is marked UNVERIFIED, never stated as done.
GATE BRIEF rule line: Empirical proof (Shyam, 2026-11-30): be empirical, prove it empirically. Each acceptance check and each behavior claim (what the code now do
GATE BRIEF rule copies: 1
GATE BRIEF last line: Never call emp. Never print secrets.
```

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
does not set `reviewerAlias`, so the print exits with a traceback. `ticket start
shyamsivakumar/alpha-agent#438 --print-brief` refuses because alpha-agent is not in the repo's
`coordinator/config/tickets.json`. No mac-ops pull request is open, so the CLI gate printer has
nothing to build either. The nearest equivalent is the pair of live prints above: the same
functions the two printers call, with the real issue and the real pull request head.
