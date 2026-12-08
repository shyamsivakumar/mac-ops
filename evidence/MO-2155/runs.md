# MO-2111 / #2155 Proof Runs & Live Side-by-Side Comparison

## 1. Red on `origin/main` (`7e472adda76312a353fc55774cd366b65e5c5216`)

### Proof command on `origin/main`
```
$ python3 -m unittest tests.test_v2_tick_current_state_proof
ModuleNotFoundError: No module named 'tests.test_v2_tick_current_state_proof'
Ran 1 test in 0.000s
FAILED (errors=1)
```

### Live dry-run baseline on `origin/main` (`2026-12-06T22:36:14Z`)
```
$ python3 coordinator/v2/tick.py --dry-run --json
elapsed: 5.5965s | unknown_count: 39 | unreadable: 0
counts: {'journal_event': 1498, 'gh_merge': 20, 'gh_comment': 5, 'gh_close': 42, 't3_settle': 5174, 'claim_release': 40, 't3_launch': 438, 'gh_label': 356, 'board_sync': 2}
unknown reasons: [('unknown_event', 'ticket_abandoned'): 35, ('unknown_event', 'board_refused'): 2, ('unknown_event', 'scope_read_failed'): 2]
```

## 2. Green on branch head

### Proof command
```
$ python3 -m unittest -v tests.test_v2_tick_current_state_proof
test_failure_paths_unreadable_partial_malformed_and_true_unknowns (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... ok
test_fetch_current_multi_repo_paginated_t3_and_mid_wait_state_changes (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... ok
test_settled_history_plans_nothing_and_only_open_work_is_planned (tests.test_v2_tick_current_state_proof.V2TickCurrentStateProofTests) ... ok

----------------------------------------------------------------------
Ran 3 tests in 0.012s

OK
```

### Live dry-run twice in a row (post self-review fixes, `2026-12-06T23:07Z`)
```
RUN1: 6.8641s | unknown_count: 0 | unreadable: 0 | counts: {'journal_event': 14, 'gh_comment': 2, 't3_settle': 5, 't3_launch': 10, 'gh_label': 2, 'board_sync': 1}
RUN2: 6.8223s | unknown_count: 0 | unreadable: 0 | counts: {'journal_event': 14, 'gh_comment': 2, 't3_settle': 5, 't3_launch': 10, 'gh_label': 2, 'board_sync': 1}
IDEMPOTENT: True (len=34, identical (kind, target, detail) sequence across both runs; 0 growth; +1 gate vs 22:56Z is newly opened PR #2156 itself)
```

## 3. Live Side-by-Side Comparison (`2026-12-06T22:56Z`)

Current live GitHub + T3 state across all 13 configured repos:
- Live open PRs: 14 total (2 draft: `alpha-agent#675`, `#703`; 12 non-draft: `Concerning#128`, `CineJar#85`, `CineJar#88`, `alpha-agent#770`, `#772`, `#775`, `#776`, `#777`, `#779`, `#780`, `#781`, `tunerise#169`). 0 gate-PASS unmerged PRs.
- Live open issues: 35 total across 13 repos.
- Live T3 state (`coordq status` / `t3_thread_list settled=false`): `cap=999`, `live=2` (`MO-2111` / `#2155` and `AT#770 gate findings`), `queued=0`.

| Category | Old loop (`drive.log` + `lanes.log` at 22:54–22:56Z) | `v2/tick.py --dry-run --json` (22:56:02Z) | Before (`origin/main`) | Explanation of every difference |
|---|---|---|---|---|
| `gh_merge` | 0 merges (0 gate-PASS PRs open) | **0** | 20 (all already merged/test PRs) | Exact match (0 merges of already-merged or closed PRs). |
| `gh_close` | 0 closes | **0** | 42 (41 closed + `#740` with open PR `#779`) | Exact match (0 closes of already-closed issues; `#740` skipped because open PR `#779` references it). |
| `t3_launch` (build) | 0 starts (`MO` busy with `#2155`, `JAR`/`TNR` at `maxBuilders=1`, `AT` busy with `#770`) | **2** (`alpha-agent#725`, `alpha-agent#727`) | 356 | Both `#725` and `#727` are open `stage:todo`, `priority:1`, `type:standard` issues with no open PR and no live T3 thread. The old loop skipped `AT` starts because `alpha-agent` has a running fixer (`#770`) under `lanes=1`, whereas `tickets.json` has no `maxBuilders` cap on `alpha-agent` so `v2/start.py` admits up to 3 starts per pass. Zero launches for closed issues, `stage:started`, `stage:backlog`, or issues with a live thread (`#2155`). |
| `gh_label` | 0 labels | **2** (`stage:started` on `alpha-agent#725`, `#727`) | 356 | 1:1 paired with the 2 build launches above (`require_key` gated); 0 labels planned for issues already carrying `stage:started` or `stage:parked`. |
| `t3_launch` (gate) | 0 gates (`TNR#169` deferred for floor `maxBuilders=1`; `AT#775` WIP without `Builder check: PASS`; `AT#772` waiting next gatekeep cycle) | **3** (`alpha-agent#772` at `3b6b468f`, `alpha-agent#775` at `b70f319a`, `tunerise#169` at `d7ef9085`) | 66 | All 3 are live open non-draft PRs whose live head has no gate verdict yet (`#772` and `#169` moved to new heads not yet gated in the journal; `#775` is not in the journal and v2 `gate.py` does not inspect PR body `Builder check` markers or per-repo `maxBuilders` on review launches). |
| `t3_launch` (fix) | 0 fixes (`JAR#88` deferred for floor `maxBuilders=1`; `JAR#85` and `AT#770` already running fixers; `NING#128` fix-idle) | **4** (`CineJar#88`, `alpha-agent#776`, `#777`, `#779`) | 16 | All 4 are live open PRs with `gate=FAIL` on their current head and no active fixer thread (`JAR#85`, `AT#770`, `NING#128`, `AT#780`, `AT#781` are all correctly skipped as in-flight/idle/round-cap). Old `lanes.log` deferred `JAR#88` on `maxBuilders=1`; `AT#776/#777/#779` are unfixed FAIL heads in the journal. |
| `t3_settle` | 1 idle-settle (`mcp:launch:361383ff...`) | **5** (`44013aea`, `1b871a5c`, `0d4231a2`, `ac08317c`, `97f81754`) | 5,174 | All 5 are genuinely `settled=false` threads in T3 right now with terminal `interrupted`/`failed` status (`MO#1744`, `JAR#87`, `AT#724`, `TNR design passes`, `Alpha design Fable`), deduplicated to 1 settle per thread. Neither of the 2 live running threads (`MO-2111` `#2155` and `AT#770`) is touched. |
| `gh_comment` | 0 | **2** (`round_cap` on open `alpha-agent#780`, `#781`) | 5 | Both `#780` and `#781` are live open PRs at round cap without a `round_cap` journal receipt yet; old closed PRs (`#685`, `#729`, `#747`) are no longer planned. |
| `claim_release` | 0 (1 live claim on `#2155`) | **0** | 40 | Historical superseded claims are no longer re-released; live claim on `#2155` stays held. |
| `board_sync` | unchanged (3 cards on `decisions.json`) | **1** (`decisions`: 2 live cards `claude-fable-spend-limit` + `round-cap:alpha-agent#770`) | 2 (125 + 189 historical cards) | Closed/merged PR and issue cards are filtered out; `mac-ops-owner.json` needs 0 changes; `decisions.json` has only live open cards. |
| `journal_event` | — | **15** (3 live PR holds, 1 live reap, 11 `stage:todo` open-issue refusals) | 1,499 | Only current open PRs/issues/unsettled threads emit journal events (down 99%). |
| `unknown_count` | 0 | **0** | 39 | `ticket_abandoned` (35), `board_refused` (2), `scope_read_failed` (2) classified via `journal.KNOWN_EVENTS`. |
