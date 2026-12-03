# Seshi local capture

The first attempt started with no Seshi config or local session store. The preview below ran before the local install with `@dosu/seshi@0.49.0` and exited 0. Paths use `~` for the Mac user's home directory. [Pinned Seshi layout](https://github.com/dosu-ai/seshi/blob/v0.49.0/spec/layout.md)

```text
$ seshi capture install --dry-run
dry run: nothing was changed; seshi capture install would:
install claude-code
  modify    ~/.claude/settings.json (seshi's hooks and status line)
  create    ~/.claude/seshi-statusline.json (your status line, which seshi's runs first)
  create    ~/.claude/skills/session-capture/SKILL.md (the /session-capture skill)
install codex
  modify    ~/.codex/config.toml (notify runs seshi's hook after every turn)
  modify    ~/.codex/hooks.json (seshi's session-start and prompt hooks)
  create    ~/.agents/skills/session-capture/SKILL.md (the /session-capture skill)
install cursor
  modify    ~/.cursor/hooks.json (seshi's hooks)
  modify    ~/.cursor/cli-config.json (seshi's status line in the Cursor CLI)
  create    ~/.cursor/skills/session-capture/SKILL.md (the /session-capture skill)
install opencode
  create    ~/.config/opencode/plugins/seshi.js (seshi's plugin, which hands each turn to seshi)
  create    ~/.config/opencode/seshi/tui.js (seshi's TUI plugin (Session Capture's status))
  create    ~/.config/opencode/command/session-capture.md (the /session-capture command)
  create    ~/.config/opencode/tui.json (lists seshi's TUI plugin)
  modify    ~/.config/opencode/cli.json (lists seshi's TUI plugin)
install pi
  create    ~/.pi/agent/extensions/seshi.ts (seshi's extension: its hooks and /session-capture)
create ~/.local/state/seshi/state.json (the agents seshi captures)
```

Seshi's preview also reported that it chains the existing Claude Code status line and Codex notify program. `seshi local capture --no-backfill` identified a new `file://` destination at `~/.local/share/seshi/store`. It planned to create the layout marker, a local storage check receipt, and `~/.config/seshi/config.toml`.

## Test baseline

On `origin/main` at `c03a1cc2b09e98d5056a2b7735117ff67b394cef`, `python3 -m unittest tests.test_history_store` exited 1 with `ModuleNotFoundError: No module named 'tests.test_history_store'`.

## Local install

```text
$ npm install --global --prefix "$HOME/.local" --ignore-scripts --no-audit --no-fund @dosu/seshi@0.49.0
added 2 packages
$ seshi init --serverless --url "file://$HOME/.local/share/seshi/store"
This machine now writes file:///Users/shyamsivakumar/.local/share/seshi/store directly
marker        created (seshi/layout/2, mode serverless)
storage test  conditional uploads ok; conditional deletes ok
bucket key    none (a folder)
$ seshi capture install
installed claude-code
installed codex
installed cursor
installed opencode
installed pi
$ seshi capture status
Session Capture: capturing
capture is on (global)
uploads go to: serverless
uploader: not running · 0 queued
```

The actual Codex install changed its config and hooks. The preview also listed a skill file. The install did not report creating it. The install used a local folder and omitted the optional service and backfill.

## Live read

Before the capture install, the December 3 UTC journal had 7,564 rows across 65 event types and the session store was absent. After installing, the command below compared the default with the rollback setting against the live sources. It prints counts and elapsed time.

```bash
python3 - <<'LIVE'
from datetime import datetime, timezone
from time import monotonic
from coordinator.bin.history_store import query

day = datetime(2026, 12, 3, tzinfo=timezone.utc)
start = day.timestamp()
end = start + 86400
sql = '''
SELECT
  (SELECT count(*) FROM journal WHERE ts >= ? AND ts < ?),
  (SELECT count(DISTINCT event) FROM journal WHERE ts >= ? AND ts < ?),
  (SELECT count(*) FROM sessions WHERE substr(coalesce(active_at, updated_at), 1, 10) = ?)
'''
for name, config in (("off", {"historyStore": "off"}), ("default", None), ("duckdb", {"historyStore": "duckdb"})):
    began = monotonic()
    print(name, query(sql, (start, end, start, end, str(day.date())), config=config),
          f"{monotonic() - began:.3f}s")
LIVE
```

```text
off [(7645, 65, 0)] 0.712s
default [(7647, 65, 0)] 0.704s
duckdb [(7647, 65, 0)] 1.296s
```

The live journal gained two rows between the first and second reads. Seshi had zero stored sessions for the sampled day. The fixture test uses a published session and runs the same join and refusal cases with each configured engine. `python3 -m unittest -v tests.test_history_store` ran `test_history_contract` and returned `OK` with DuckDB 1.4.4 installed.

### Live capture follow-up

A second read of the same December 3 UTC window on the local branch at `3ba310d38f3004356a1aa160e5a872b95b460a11` returned:

```text
default [(7719, 65, 6)]
```

The query counted 7,719 journal rows across 65 event types and six stored Seshi sessions. Use the default configuration in the command above to repeat the count. The query reads session metadata and prints aggregate counts.

### Second attempt

`seshi capture install --dry-run` reported 13 unchanged paths, including the capture state file. The idempotent `seshi capture install --json` exited 0. `seshi capture status --json` reported the serverless `file://` target at `~/.local/share/seshi/store`, five hook integrations, and no uploader service. Capture was already live from the first attempt.

Repeating the UTC-day query above against the live folders returned:

```text
off [(7939, 65, 0)] 0.545s
default [(7939, 65, 21)] 0.562s
duckdb [(7939, 65, 21)] 1.181s
```

The three columns are journal rows, distinct event types and stored Seshi sessions active that day. The live flag added 21 session rows and retained all 7,939 journal rows. SQLite and DuckDB returned the same counts.

## Failure paths checked

- A mid-wait state change does not apply because the query has no wait or retry workflow.
- `test_history_contract` refuses unknown configuration, INSERT, UPDATE, DELETE, ATTACH, and multiple statements.
- The same fixture proves that a malformed journal line leaves the other events readable. A missing Seshi folder produces a warning and leaves the journal query available.
- The fixture joins two journal rows to one Seshi session and checks that the rollback setting exposes zero session rows. It preserves numeric and textual ticket IDs and compares the source files byte for byte after the refused queries.

## Repository ownership

`policy/fr_dp.json` assigns `history_store.py` to Report. The generated `coordinator/PARTS.md` records the owner. Report already depends on Journal and Intake, and the dependency check verifies that the query adds no coupled cells. The part-map check requires both files for every new coordinator module.

`python3 scripts/part_map_check.py` reported `15 parts, 78 files, 0 unowned, callers match the graph`.

Use `{"historyStore": "off"}` in the tickets config to query the journal alone. The local capture rollback is `seshi capture uninstall`, which removes the hooks and keeps existing stored sessions. [Seshi capture documentation](https://github.com/dosu-ai/seshi/blob/v0.49.0/docs/capture.md)
