# MO-2096 Empirical Proof Runs

## 1. Red on `origin/main` (`589f16892e9ecff697a23a88e3e5faaf9d08b3c2`)

Command:
```
python3 -m unittest tests.test_stage2_restored_proofs
```

Output (exit 1):
```
E
======================================================================
ERROR: test_stage2_restored_proofs (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_stage2_restored_proofs
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_stage2_restored_proofs'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green on branch (`1dd0b447bb3db7df15c99170e5b48915688cc10b`)

Command:
```
python3 -m unittest tests.test_stage2_restored_proofs
```

Output (exit 0):
```
..............
----------------------------------------------------------------------
Ran 14 tests in 3.317s

OK
```

## 3. Deliberate breaks (each recorded red in a detached worktree of `1dd0b447b`)

### Break 1 — #1992 / #2007 journal churn cap dropped from `tests/case_merge_watch_proof.py`
Mutation: replace `len(mw) + len(jc) + ins + dele, 150` with `len(mw) + len(jc), 150`.
Command: `python3 -m unittest tests.test_stage2_restored_proofs.TestMergeWatchJournalChurnCap` (exit 1)
```
FAIL: test_journal_insert_churn_exceeds_cap (tests.test_stage2_restored_proofs.TestMergeWatchJournalChurnCap)
AssertionError: AssertionError not raised
Ran 4 tests in 0.022s
FAILED (failures=2)
```

### Break 2 — #2006 / #2010 `coordinator/bin/core_status.py` grown by 1 line (924 -> 925)
Mutation: append `# deliberate 1-line growth` to `coordinator/bin/core_status.py`.
Command: `python3 -m unittest tests.test_stage2_restored_proofs.TestCoreStatusModuleBound` (exit 1)
```
FAIL: test_bound_matches_current_layout_and_passes (tests.test_stage2_restored_proofs.TestCoreStatusModuleBound)
AssertionError: 925 not less than or equal to 924
Ran 3 tests in 0.010s
FAILED (failures=1)
```

### Break 3 — #2025 / #2031 six restored behavioral checks (one break per check)

- **3a (`scripts/worktree_create.py` — remove `"cairn"` from `EXCLUDED`):**
  Command: `python3 -m unittest tests.test_stage2_restored_proofs.TestRestoredWorktreeCreateFallback` (exit 1)
  ```
  - ('git-worktree', 'repo_not_inited')
  + ('git-worktree', 'excluded_repo')
  Ran 1 test in 0.667s
  FAILED (failures=1)
  ```
- **3b (`install_coordinator.py` — disable `require_real_home()`):**
  Command: `python3 -m unittest tests.test_stage2_restored_proofs.TestRestoredCoordinatorHomeGuard` (exit 1)
  ```
  AssertionError: RuntimeError not raised
  Ran 2 tests in 0.280s
  FAILED (failures=1)
  ```
- **3c (`coordinator/bin/core_policy.py` — corrupt runtime line count in `size_text`):**
  Command: `python3 -m unittest tests.test_stage2_restored_proofs.TestRestoredGateBriefSizes` (exit 1)
  ```
  AssertionError: 'runtime 100 code lines in 1 code files' not found in 'Computed counts, from the same function as `ticket size`; do not recount: runtime 0 code lines in 1 code files (caps 150 lines, 3 files); proof, fixture and evidence lines 340. The cap counts runtime code only.'
  Ran 1 test in 0.001s
  FAILED (failures=1)
  ```
- **3d (`install_coordinator.py` — make `unsourced_code` return `[]`):**
  Command: `python3 -m unittest tests.test_stage2_restored_proofs.TestRestoredLocalOnlyCodeExemption` (exit 1)
  ```
  - []
  + ['rogue.sh', 'stray.py']
  Ran 1 test in 0.002s
  FAILED (failures=1)
  ```
- **3e (`coordinator/bin/ticket` — bypass `edited_proof_or_test` in `cmd_size`):**
  Command: `python3 -m unittest tests.test_stage2_restored_proofs.TestRestoredTicketSizeCommand` (exit 1)
  ```
  AssertionError: 0 == 0
  Ran 1 test in 1.044s
  FAILED (failures=1)
  ```
- **3f (`coordinator/bin/core_policy.py` — force `failure_class` to return `"logic"`):**
  Command: `python3 -m unittest tests.test_stage2_restored_proofs.TestRestoredVerdictFailureClass` (exit 1)
  ```
  AssertionError: 'logic' != 'environment'
  Ran 1 test in 0.001s
  FAILED (failures=8)
  ```
- **3g (`scripts/worktree_create.py` — force `try_clove` to fall back instead of returning `"clove"`):**
  Command: `python3 -m unittest tests.test_stage2_restored_proofs.TestRestoredWorktreeCreateFallback` (exit 1)
  ```
  AssertionError: Tuples differ: ('git-worktree', 'forced_fallback') != ('clove', None)
  Ran 1 test in 2.054s
  FAILED (failures=1)
  ```

## 4. Green under default macOS `TMPDIR` and `TMPDIR=/tmp` (`62523ff80`)

Commands:
```
env -u TMPDIR python3 -m unittest -v tests.test_stage2_restored_proofs tests.test_orphan_script_proofs_removed_proof
TMPDIR=/tmp python3 -m unittest tests.test_stage2_restored_proofs
```

Outputs (both exit 0):
```
Ran 17 tests in 8.906s
OK
Ran 14 tests in 5.941s
OK
```
