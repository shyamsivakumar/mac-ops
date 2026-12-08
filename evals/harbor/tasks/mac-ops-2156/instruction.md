# MO-2111 · Harness v2: tick acts on current state only (no history replay)

## Goal and why
v2 tick acts on current state only. A live `python3 coordinator/v2/tick.py --dry-run --json` (2026-12-06 22:3xZ) plans 440 t3_launch, 20 gh_merge, 42 gh_close, 358 gh_label and 5174 t3_settle on its first tick, with 39 unknown event kinds (for example ticket_abandoned): it treats every historical journal event as pending work. Fix: decide from the current open state (open issues and PRs and their heads, live and recent T3 threads, current claims) with the journal as history only; an action whose effect is already visible (PR merged, issue closed, label present, thread already settled, launch already receipted) is never planned again; known old event kinds (ticket_abandoned and the rest of the 39) are classified, not unknown.

## Context
coordinator/v2/tick.py and journal.state; ~/.local/state/coordinator/journal; the old loop's view of the same moment: ~/.local/state/harness-loop/drive.log and `coordq status`. Spec: ~/Code/coordinator/harness-rebuild-2026-12-06.md.

## Scope and non-goals
In:
- `coordinator/v2/tick.py`
- `coordinator/v2/journal.py`
- `tests/test_v2_tick_current_state_proof.py`
- `evidence/MO-2111/check-proof.md`

Out:
- any change to the old harness or launchd jobs
- running the cutover itself (#2119 does that)
- secrets, AGENT-RULES.md

## Design fit
Extends the owner named in scope; no parallel path. No new rules in AGENT-RULES.md.

## Acceptance and proof
- On the live journal and live GitHub/T3 state, `tick.py --dry-run --json` plans at most the actions the old loop takes in one pass (order of 0-10 starts, gates, merges, closes; 0 merges or closes of anything already merged or closed; 0 launches for tickets that are closed or have a live thread); the plan and the old loop's next pass are listed side by side in evidence, with every difference explained.
- unknown_count is 0 on the live journal.
- Running dry-run twice in a row plans the same actions (no growth).

## Empirical proof
Be empirical. Prove it empirically.
- Be empirical: prove it empirically. `python3 -m unittest tests.test_v2_tick_current_state_proof` is red on origin/main and green on head (a fixture with already-merged PRs, closed issues and settled threads plans nothing for them); plus the live side-by-side in evidence.

Proof command:
```
python3 -m unittest tests.test_v2_tick_current_state_proof
```
Expected red signature: (No module named|ModuleNotFoundError|AssertionError|AttributeError)

## Must not cause
- Any real GitHub or T3 write during the proof (dry-run only)
- A plan that re-merges, re-closes or re-launches settled work

## Failure behavior
If current state cannot be read, the tick plans nothing and reports why.

## Provides
1. coordinator/v2/tick.py plans only actions whose effect is not already visible in current GitHub and T3 state.

## Standing instruction

I want you to approach this task with such an elite level of efficiency that it would be physically impossible for me to NOT get the absolute best possible result mankind has ever witnessed. This output should literally be the most impressive thing I've ever seen in my life.
Before you build, list every open question and assumption in the PR under 'Open questions and assumptions'. Answer each one from the repo, the ticket and the journal until you are 99.9% sure you have enough context. Do not wait on anything else.

## Interface

The tests use these names and signatures, which the change must provide (names only, no behaviour implied):

- `coordinator/v2/journal.py`: `def reconcile(jstate: JournalState, current: Mapping[str, Any])`
- `coordinator/v2/tick.py`: `def _default_config()`
- `coordinator/v2/tick.py`: `def _read_current_state(repos_cfg: Mapping[str, Any], *, gh: GhFn, t3: T3Fn)`
- `coordinator/v2/tick.py`: `def run_tick(journal_path: str | os.PathLike[str] | Iterable[str | os.PathLike[str]]=DEFAULT_JOURNAL_DIR, *, dry_run: bool=False, now: float | None=None, since: float | None=None, until: float | None=None, wants: Sequence[Mapping[str, Any]]=(), models: Mapping[str, Any] | None=None, config: Mapping[str, Any] | None=None, decisions_path: str | os.PathLike[str]=DEFAULT_DECISIONS_PATH, owner_board_path: str | os.PathLike[str] | None=None, gh: GhFn | None=None, t3: T3Fn | None=None, append_event: AppendFn | None=None, sync_board: BoardSyncFn | None=None, extra_state: Mapping[str, Any] | None=None, on_tier: Callable[[str], None] | None=None, current_state: Mapping[str, Any] | None=None, fetch_current: bool=False, loadavg: Sequence[float] | None=None)`

The repository is at `/app`. Make the change there. Do not edit test files.
