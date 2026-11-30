# MO-1297 / #1023 · P18 Promotion Gate Runs

- **llmwiki file**: `source/docs/reference/harness-manifesto.md` (branch `feat/p18-harness-manifesto`, `python3 scripts/ci_acceptance.py` -> `ACCEPTANCE_OK all`)
- **mac-ops script**: `scripts/check_manifesto_status.py` (`147` lines, `ruff check` clean)

## Verbatim Check Output

### 1. Real manifesto (`0 Proven, 13 Planned, 14 Idea`)

```text
$ python3 scripts/check_manifesto_status.py ~/Code/.worktrees/llmwiki/p18-manifesto/source/docs/reference/harness-manifesto.md
MANIFESTO_OK: 0 Proven, 13 Planned, 14 Idea
```

### 2. Scratch-copy rejection (red) & supported Proven acceptance (green)

Run against temporary copies in `/tmp` (repo untouched):

```text
bad_no_evidence rc=1
MANIFESTO_FAIL: 1 Proven, 12 Planned, 14 Idea
  - line 20: P2 marked Proven without #844 evidence link, noise band, judge validation note
bad_missing_judge rc=1
MANIFESTO_FAIL: 1 Proven, 12 Planned, 14 Idea
  - line 20: P2 marked Proven without judge validation note
good_proven rc=0
MANIFESTO_OK: 1 Proven, 12 Planned, 14 Idea
```

### 3. Lint

```text
$ ruff check scripts/check_manifesto_status.py
All checks passed!
```

## Adversarial Refusal Check

Scratch copy with `P2 | ... | Proven | #1009 | #844 runs.md — no noise band; judge not validated`:
```text
exit=1
MANIFESTO_FAIL: 1 Proven, 12 Planned, 14 Idea
  - line 20: P2 marked Proven without #844 evidence link, numeric noise band, affirmative judge validation note
```

Scratch copy with `P2 | ... | Proven | #1009 | #844 https://example.org/ noise band=2; agreement=0%` (arbitrary external URL + bare `agreement=0%` without judge/Shyam validation):
```text
exit=1
MANIFESTO_FAIL: 1 Proven, 12 Planned, 14 Idea
  - line 20: P2 marked Proven without #844 evidence link, affirmative judge validation note
```

Scratch copy with `P2 | ... | Proven | #1009 | #844 https://example.org/evidence/demo/runs.md noise band=2; Shyam-validated judge` (evidence-shaped substring inside arbitrary external URL):
```text
exit=1
MANIFESTO_FAIL: 1 Proven, 12 Planned, 14 Idea
  - line 20: P2 marked Proven without #844 evidence link
```

Scratch copy with `P2 | ... | Proven | #1009 | #844 evidence/MO-1009/runs.md — lift +12.0 pts, paired_se=4.0; Shyam-validated judge`:
```text
exit=0
MANIFESTO_OK: 1 Proven, 12 Planned, 14 Idea
```

## Held-out clause, 2*SE, numeric & URL regression runs

```text
PASS heldout_pass_se: expected=True got=True | held-out lift +12.0 pts, paired_se=4.0
PASS heldout_fail_se: expected=False got=False | held-out lift +5.0 pts, paired_se=4.0
PASS heldout_pass_2se: expected=True got=True | held-out lift +5.0 pts, 2 * paired_se=4.0
PASS heldout_fail_2se: expected=False got=False | held-out lift +4.0 pts, 2 * paired_se=4.0
PASS cross_clause_train_se: expected=False got=False | held-out lift=10. Training paired_se=2
PASS same_clause_train_se: expected=False got=False | held-out lift=10, training paired_se=2
PASS multi_lift_fail_one: expected=False got=False | held-out lift +12.0 pts and lift +3.0 pts, paired_se=4.0
PASS multi_lift_pass_both: expected=True got=True | held-out lift +12.0 pts and lift +9.0 pts, paired_se=4.0
PASS sci_notation_pass: expected=True got=True | held-out lift 1.5e1, paired_se=2.5e0
PASS grouped_num_pass: expected=True got=True | held-out lift 1,200, noise band 500
PASS malformed_suffix_se: expected=False got=False | held-out lift +12, 4x paired_se
PASS malformed_suffix_band: expected=False got=False | held-out lift +12, 4x noise band
PASS adjacent_metric_train_lift: expected=False got=False | training lift +20, held-out lift +5, noise band 6
PASS pending_intervening: expected=False got=False | held-out pending lift +12, paired_se=2
PASS valid_blob: expected=True got=True | https://github.com/shyamsivakumar/mac-ops/blob/main/evidence/MO-844/runs.md
PASS valid_comment: expected=True got=True | https://github.com/shyamsivakumar/mac-ops/issues/844#issuecomment-12345
PASS valid_rel: expected=True got=True | evidence/MO-1009/runs.md
PASS bad_external: expected=False got=False | https://example.org/evidence/demo/runs.md
PASS bad_issue_only: expected=False got=False | https://github.com/shyamsivakumar/mac-ops/issues/844
```
