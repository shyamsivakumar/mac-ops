# MO-2098 / #2100 Proof Runs

Proof command: `python3 -m unittest tests.test_v2_land_replay_proof`

## Red on `origin/main` (`a091ec821f1ae348258ad2fcc8a64de790506e21`) — missing-module check

`coordinator/v2/land.py` and `tests/test_v2_land_replay_proof.py` do not exist on `origin/main` (matches ticket `Expected red signature: (No module named|ModuleNotFoundError|AttributeError|AssertionError|ImportError)`):

```text
$ python3 -m unittest tests.test_v2_land_replay_proof
E
======================================================================
ERROR: test_v2_land_replay_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_land_replay_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_land_replay_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## Green on branch `mo2100-v2-land-decide` (post self-review fixes)

```text
$ python3 -m unittest -v tests.test_v2_land_replay_proof
Ran 11 tests OK
```

## 2026-12-05 Replay Agreement and Mismatches (strictly non-circular pre-action prefixes)

Source journal: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`4,071` UTC `2026-12-05` rows; `0` unknown event shapes). Every pre-merge decision is cut strictly before `merge_intent`/`merged`, every hold decision is cut strictly before `merge_held`/`merge_hold`/`round_cap`, and every close decision is cut strictly before `ticket_closed`.

- **Real PRs with a journaled gate verdict (pre-merge + pre-hold)**: **49 / 49 (100.00%)** (`32` PASS merges, `11` loose FAIL merges on ticketed `mac-ops` PRs, `4` non-circular `round_cap` holds derived from 3 prior FAIL reviews before `round_cap`, `2` non-loose FAIL waits).
- **Ticket-close PRs (post-merge, strictly before `ticket_closed`)**: **4 / 4 (100.00%)** (`alpha-agent#751, #754`, `mac-ops#1927, #1936`).
- **Intermediate FAIL heads on non-loose repos (`alpha-agent`)**: **13 / 13 (100.00%)** (0 premature merges).
- **Mid-flight gate running prefixes**: **53 / 53 (100.00%)** (`wait`).
- **All real harness-touched PRs (including 4 `path=harness` merges with no journaled `gate_verdict`)**: **49 / 53 (92.45%)** (`0` `new_bug` mismatches; all 4 mismatches classified as `old_bug_unlogged_harness_verdict`, where `drive.py` read the gate thread out-of-band via `t3mcp` and merged without writing `gate_verdict` to the journal):
  1. `shyamsivakumar/mac-ops#1923`: old `merge` vs v2 `wait` (`no_gate_verdict`, `old_bug_unlogged_harness_verdict`)
  2. `shyamsivakumar/mac-ops#1926`: old `merge` vs v2 `wait` (`no_gate_verdict`, `old_bug_unlogged_harness_verdict`)
  3. `shyamsivakumar/mac-ops#1931`: old `merge` vs v2 `wait` (`no_gate_verdict`, `old_bug_unlogged_harness_verdict`)
  4. `shyamsivakumar/mac-ops#1935`: old `merge` vs v2 `wait` (`no_gate_verdict`, `old_bug_unlogged_harness_verdict`)
- **Independent Dec 2026 zero-witness merge audit (through 2026-12-06)**: **662 / 662** merged heads checked; independent regex scanner matched **5** unmerged `alpha-agent` mentions and **0** merged heads (`indep_merged_mentions = []`, `v2_flagged = []`).
