# MO-2143 / #2212 Empirical Proof Runs

## 1. Red run on `origin/main` (`f95de90c99b455214b94821d7904f6903851e638`)

Command:
```sh
python3 -c "import pathlib,sys; old=[p for p in ('coordinator/overnight','coordinator/bin/coordq','coordinator/bin/lane_cards.py','coordinator/bin/supervisor.py') if pathlib.Path(p).exists()]; print('old harness present:', old); sys.exit(1 if old else 0)"
```

Output (exit 1):
```text
old harness present: ['coordinator/overnight', 'coordinator/bin/coordq', 'coordinator/bin/supervisor.py']
```

Matches expected red signature `old harness present: \['coordinator/overnight'`.

## 2. Green run on branch `mo2212-delete-old-harness` (`58388b7f041849a3557b55255f303a1e956c627e`)

Command:
```sh
python3 -c "import pathlib,sys; old=[p for p in ('coordinator/overnight','coordinator/bin/coordq','coordinator/bin/lane_cards.py','coordinator/bin/supervisor.py') if pathlib.Path(p).exists()]; print('old harness present:', old); sys.exit(1 if old else 0)"
```

Output (exit 0):
```text
old harness present: []
```

## 3. Full check receipt (`evidence/MO-2212/check-proof.md`)

- Checked commit: `58388b7f041849a3557b55255f303a1e956c627e` (`Working tree clean when the checks ran: yes`)
- Run result: `passed` (wall time `107s`, down from `230s` before old-harness deletion)
- `test isolation`: `207 tests ran (unittest exited 0)`, `gh-usage rows for mac-ops-test 0`, `skips.log lines 0`, isolation tests passed
- `lane selection`: `passed` (`PASS v2-lane-selection`)
- `installed v2 smoke`: `passed` (`exit 0, 5 v2 smoke checks PASS`)
- `ruff F,B`: `passed` (`24 findings, all in the baseline`, down from `43`)
- `mypy`: `passed` (`7 modules, no issues`)
- `finding rules`, `TLC heavy queue model`, `heavy help`, and all 59 changed Python syntax checks: `passed`

## 4. Mirrored-host `install_v2` + `verify_v2` + kept CLI smoke

Mirrored all 88 live `~/.local/bin/* -> ../lib/coordinator/current/*` symlinks and existing `dev.coordinator.v2.tick.plist` into a temp `$HOME` with `PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/bin:/bin"` and ran `install_v2` + `verify_v2(main_ref="HEAD", fetch=False)`:

```text
Real host coordinator symlinks mirrored: 88
Wrote 53 v2 coordinator files.
verify_v2: {"match": true, "jobs_ok": true, "differ": [], "retired_bin_links": [], "retired_plists": [], "drive_pids": []}
After install_v2 symlinks: 37 (removed 51), dangling: []
gh --version: 0 gh version 2.104.0 (2026-11-12)
ticket open --help: 0 usage: ticket open [-h] --repo REPO --title TITLE [--body BODY]
ticket set --help: 0 usage: ticket set [-h] --stage {todo,started,backlog,hold,done} ref
import alarms & models: 0 board_update 2
```

Also verified in `tests/test_v2_cutover_proof.py::V2ToolsAndRetiredLinksTests`:
- Smoke failure rolls back both `~/.local/lib/coordinator/current` and all removed retired symlinks.
- Stripped `PATH=/usr/bin:/bin` preserves existing `~/.local/bin/gh -> ../lib/coordinator/current/gh` in the new release so `gh` never dangles.

## 5. Live host `dev.coordinator.v2.tick` status (pre-merge observation)

Note: `install_coordinator.py` `require_main_source()` requires the canonical `~/Code/mac-ops` checkout on `main == origin/main`; live host `python3 install_coordinator.py install --v2 && python3 install_coordinator.py verify --v2` runs immediately after squash-merge per `## Finish`. Live `dev.coordinator.v2.tick` on this host is healthy across consecutive ticks:

```text
$ launchctl print gui/$(id -u)/dev.coordinator.v2.tick | grep -E "state =|runs =|last exit code"
	state = running
	runs = 46
	last exit code = 0
	job state = running

$ grep -E "^tick \[LIVE\]|^actions=" ~/Library/Logs/coordinator/v2-tick.log | tail -n 10
tick [LIVE] elapsed=22.175s tiers=journal -> claims -> route -> launch -> gate -> fix -> land -> reap -> start -> ask
actions=3 failed=0 appended=4 unknown=1 unreadable=0
tick [LIVE] elapsed=23.286s tiers=journal -> claims -> route -> launch -> gate -> fix -> land -> reap -> start -> ask
actions=5 failed=0 appended=8 unknown=1 unreadable=0
tick [LIVE] elapsed=27.888s tiers=journal -> claims -> route -> launch -> gate -> fix -> land -> reap -> start -> ask
actions=10 failed=0 appended=11 unknown=1 unreadable=0
tick [LIVE] elapsed=15.858s tiers=journal -> claims -> route -> launch -> gate -> fix -> land -> reap -> start -> ask
actions=8 failed=0 appended=6 unknown=1 unreadable=0
tick [LIVE] elapsed=35.392s tiers=journal -> claims -> route -> launch -> gate -> fix -> land -> reap -> start -> ask
actions=9 failed=0 appended=10 unknown=1 unreadable=0
```

## 6. Before and after line counts

| Tree | Before files | Before raw | Before code | After files | After raw | After code |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `coordinator/bin` | 65 | 26,015 | 23,072 | 0 | 0 | 0 |
| `coordinator/overnight` (all / code) | 12 (11) | 14,998 (13,433) | 11,825 | 0 | 0 | 0 |
| `coordinator/v2` | 11 | 5,487 | 4,944 | 11 | 5,487 | 4,944 |
| `coordinator/tools` (kept tools) | 0 (30 in old tree) | 0 (13,499) | 0 (11,890) | 30 | 13,498 | 11,889 |
| `tests/` (all `.py`) | 370 | 96,363 | 84,331 | 53 | 16,120 | 13,944 |
| `tests/` (`test*.py`) | 133 | 45,614 | 39,857 | 26 | 11,536 | 9,955 |
| `evidence/` (`*.py`, `*.sh`) | 136 | 17,229 | 14,682 | 34 | 4,379 | 3,824 |
