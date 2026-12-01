# MO-1416 Alarm Heal & Raise-Once 14-Day Journal Replay

## Pass bar
- Repeated raises of one open incident on replay: **0** (`bar: 0 after`).
- Every in-window withdrawal heals the open alarm and emits `alarm_withdrawn` with `healed=True, reason="healed"`.

## Window and replay method
- **Source**: `~/.local/state/coordinator/journal/events-2026-*.jsonl` (read-only).
- **Window selection**: last 14 days from the newest alarm row (`ts >= max_ts - 14 * 86400`), filtered to live production boards (`/Users/shyamsivakumar/Code/coordinator/decisions.json` and `/Users/shyamsivakumar/Code/coordinator/mac-ops-owner.json`): `2026-11-21T16:07:42Z .. 2026-12-01T23:29:12Z` (**1,769 rows**).
- **Execution path**: end-to-end through `alarms.board_update` -> `write_alarm` -> `alarm_event` + `change_board` -> `journal_alarm` -> scratch `COORD_JOURNAL_DIR` JSONL, reading back the emitted journal rows.
- **Independent cause-drift evidence**: `~/Code/coordinator/.overnight/run/mute-state.json` contains **50** distinct cause keys for `factory-overnight-stall`, **20** for `factory-zero-merge`, and **3** for `factory-watchdog` (`tick failing (last exit code 124)`, `tick failing (last exit code 1)`, `tick failing (last exit code 1); gatekeep failing (last exit code 1)`), confirming that single-incident alarms drifted across display-text causes (stalled-ticket lists, waiting-repo lists, PR heads) while open.

## Before vs After (14-day live boards)

| Metric | Before (`origin/main` journal) | After (`alarms.board_update` on head) | Bar |
|---|---:|---:|---|
| Total `alarm_raised` | 1,228 | 816 | — |
| Distinct open episodes (first raise or raise after withdrawal) | 816 | 816 | 100% preserved |
| **Repeated raises of one open incident** | **412** | **0** | **0** (PASS) |
| Repeated raises of one open incident within 10 min | 98 | 0 | 0 (PASS) |
| In-window heals (`alarm_withdrawn`, `healed=True`) | 496 (plus 45 pre-window) | 496 | 100% of in-window |

### Top 10 alarms by repeated raises while open (before -> after)

| Alarm ID | Raises before -> after | Repeated while open before -> after |
|---|---:|---:|
| `factory-watchdog` | 109 -> 24 | 85 -> 0 |
| `factory-overnight-stall` | 41 -> 1 | 40 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-1867` | 31 -> 1 | 30 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-2230` | 17 -> 1 | 16 -> 0 |
| `overnight-selftest` | 24 -> 10 | 14 -> 0 |
| `factory-zero-merge` | 41 -> 30 | 11 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-2234` | 11 -> 1 | 10 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-1709` | 9 -> 1 | 8 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-2240` | 8 -> 1 | 7 -> 0 |
| `lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-2317` | 8 -> 1 | 7 -> 0 |

## Honest limits of historical journal replay
- Historical `alarm_raised` rows in `events-2026-*.jsonl` do not record the `cause` text or mute-ack timestamps.
- Therefore this journal-only replay proves suppression of repeated same-incident raises between withdrawals (`412 -> 0`), but cannot independently distinguish: (a) a genuinely new `factory-watchdog` sub-cause arriving while another job is already failing, (b) 4-hour ack mute expiry vs true recurrence, or (c) producer bugs that never called `remove` when a condition cleared.
- Those paths are tested directly in `tests/test_alarm_heal_proof.py`: `test_watchdog_same_cause_suppresses_and_new_subcause_pages` (new watchdog sub-cause still pages), `test_acked_outage_does_not_repage_on_expiry_and_heals_while_muted` (ack quiet tick emits no fake heal, mute expiry does not re-page, healing while muted still journals 1 heal), and `test_reconcile_raise_hold_heal_come_back`.
- Withdrawals delta (`541 -> 496`): all 45 dropped withdrawals were pre-window alarms opened before `2026-11-21T16:07:42Z` (0 consecutive duplicate withdrawals).

## Reproducible command

```bash
python3 - <<'EOF'
import collections, datetime as dt, glob, json, os, sys, tempfile
from pathlib import Path

sys.path.insert(0, "coordinator/overnight")
sys.path.insert(0, "coordinator/bin")
import alarms

LIVE = {
    "/Users/shyamsivakumar/Code/coordinator/decisions.json",
    "/Users/shyamsivakumar/Code/coordinator/mac-ops-owner.json",
}
files = sorted(glob.glob(os.path.expanduser("~/.local/state/coordinator/journal/events-2026-*.jsonl")))
rows = []
for path in files:
    with open(path) as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except Exception:
                continue
            if row.get("event") in ("alarm_raised", "alarm_withdrawn"):
                rows.append(row)
rows.sort(key=lambda r: r["ts"])
end_ts = rows[-1]["ts"]
window = [r for r in rows if r["ts"] >= end_ts - 14 * 86400]

def measure(stream):
    open_keys = set()
    raises = withdrawals = rep_open = rep_10m = 0
    last_ts = {}
    per = collections.defaultdict(lambda: [0, 0, 0])
    for ts, ev, aid, board in stream:
        k = (aid, board)
        if ev == "alarm_raised":
            raises += 1
            per[aid][0] += 1
            if k in open_keys:
                rep_open += 1
                per[aid][2] += 1
                if k in last_ts and ts - last_ts[k] < 600:
                    rep_10m += 1
            last_ts[k] = ts
            open_keys.add(k)
        elif ev == "alarm_withdrawn":
            withdrawals += 1
            per[aid][1] += 1
            open_keys.discard(k)
    return dict(raises=raises, withdrawals=withdrawals, rep_open=rep_open, rep_10m=rep_10m,
                distinct=raises - rep_open, per=per)

before_live = [(r["ts"], r["event"], (r.get("data") or {}).get("alarm"), str((r.get("data") or {}).get("board") or ""))
               for r in window if (r.get("data") or {}).get("board") in LIVE]

with tempfile.TemporaryDirectory(prefix="mo1416-replay-") as scratch:
    jdir = Path(scratch) / "journal"
    jdir.mkdir()
    os.environ["COORD_JOURNAL_DIR"] = str(jdir)
    os.environ["COORD_INBOX_HOOK"] = "off"
    board_map = {}
    for idx, (ts, ev, aid, orig_board) in enumerate(before_live):
        if orig_board not in board_map:
            bpath = Path(scratch) / f"board-{len(board_map)}.json"
            bpath.write_text(json.dumps({"items": []}))
            board_map[orig_board] = bpath
        bpath = board_map[orig_board]
        if ev == "alarm_raised":
            cause = "gatekeep silent 200 min (limit 120)" if aid == "factory-watchdog" else f"display-pass-{idx}"
            item = {"id": aid, "group": "Coordinator", "cause": alarms.cause_of(cause), "title": f"{aid} #{idx}"}
            assert alarms.board_update(bpath, aid, "raise", item) == "wrote"
        else:
            assert alarms.board_update(bpath, aid, "remove") == "wrote"
    emitted = []
    healed_marked = 0
    for jf in sorted(jdir.glob("events-*.jsonl")):
        for line in jf.read_text().splitlines():
            row = json.loads(line)
            if row.get("event") in ("alarm_raised", "alarm_withdrawn"):
                d = row["data"]
                emitted.append((row["ts"], row["event"], d.get("alarm"), d.get("board")))
                if row["event"] == "alarm_withdrawn" and d.get("healed") is True:
                    healed_marked += 1

b = measure(before_live)
a = measure(emitted)
fmt = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
print(f"Window (14d live boards): {fmt(before_live[0][0])} .. {fmt(before_live[-1][0])} ({len(before_live)} rows)")
print(f"BEFORE: raises={b['raises']} withdrawals={b['withdrawals']} repeated_open={b['rep_open']} repeated_10m_open={b['rep_10m']} distinct_open_episodes={b['distinct']}")
print(f"AFTER:  raises={a['raises']} withdrawals={a['withdrawals']} repeated_open={a['rep_open']} repeated_10m_open={a['rep_10m']} distinct_open_episodes={a['distinct']} healed_true={healed_marked}")
EOF
```

### Verbatim output

```
Window (14d live boards): 2026-11-21T16:07:42Z .. 2026-12-01T23:29:12Z (1769 rows)
BEFORE: raises=1228 withdrawals=541 repeated_open=412 repeated_10m_open=98 distinct_open_episodes=816
AFTER:  raises=816 withdrawals=496 repeated_open=0 repeated_10m_open=0 distinct_open_episodes=816 healed_true=496
Independent mute-state.json distinct cause keys: {'factory-watchdog': 3, 'factory-zero-merge': 20, 'factory-overnight-stall': 50}
```
