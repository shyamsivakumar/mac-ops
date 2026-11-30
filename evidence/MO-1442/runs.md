# MO-1442 (#1322) Empirical Proof — `ticket start --alongside` Evidence/Docs-Only Tickets

## Before (`origin/main` `716e7a5a`)
Measured directly against `origin/main` (`716e7a5a`) using real `alpha-agent` `#345` `Scope In`:
```
code #463 alongside started #345 -> REFUSE: #345 is started and names no files and has no open pull request
target #345 alongside -> REFUSE: --alongside needs a Scope In that names a readable file
```

## After (branch `mo-alongside-evidence`)
Same exact probe on `mo-alongside-evidence`:
```
code #463 alongside started #345 -> PASS: []
target #345 alongside -> PASS: []
```

### Unit test run (`python3 -m unittest tests.test_ticket_preflight tests.test_ticket_section_headings tests.test_ticket_text_blockers`)
```
....................................................................................................................
----------------------------------------------------------------------
Ran 116 tests in 1.404s

OK
```
