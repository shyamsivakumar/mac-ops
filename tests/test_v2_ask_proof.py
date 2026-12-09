"""Proof tests and real journal replay for coordinator/v2/ask.py (Refs #2115)."""
from __future__ import annotations

import ast
import collections
from collections.abc import Mapping
from dataclasses import dataclass
import datetime
import json
import os
from pathlib import Path
import pwd
import unittest

from coordinator.v2 import ask

ROOT = Path(__file__).resolve().parents[1]
ASK_PATH = ROOT / "coordinator" / "v2" / "ask.py"
JOURNAL_REL = Path(".local") / "state" / "coordinator" / "journal" / "events-2026-12.jsonl"
DEFAULT_JOURNAL = Path.home() / JOURNAL_REL

REPO_MO = "shyamsivakumar/mac-ops"
REPO_AT = "shyamsivakumar/scrapers"
REPO_TR = "shyamsivakumar/tunerise"
REPO_SRW = "shyamsivakumar/strategy-replay-workbench"
HEAD_A = "1" * 40
HEAD_B = "2" * 40


def resolve_journal_path() -> Path:
    override = os.environ.get("V2_ASK_JOURNAL")
    if override:
        return Path(override)
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        candidate = home / JOURNAL_REL
        if candidate.is_file():
            return candidate
    return DEFAULT_JOURNAL


def _utc_ts(year: int, month: int, day: int, hh: int = 0, mm: int = 0, ss: int = 0) -> float:
    return datetime.datetime(year, month, day, hh, mm, ss, tzinfo=datetime.timezone.utc).timestamp()


def _load_journal(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if s:
                rows.append(json.loads(s))
    return rows


def _day_bounds(day: str) -> tuple[float, float]:
    y, m, d = (int(p) for p in day.split("-"))
    start = datetime.datetime(y, m, d, tzinfo=datetime.timezone.utc)
    return start.timestamp(), (start + datetime.timedelta(days=1)).timestamp()


def _day_rows(rows: list[dict], day: str) -> list[dict]:
    sod, next_midnight = _day_bounds(day)
    return [r for r in rows if isinstance(r.get("ts"), (int, float)) and sod <= r["ts"] < next_midnight]


def _reconstruct_legacy_board(rows: list[dict]) -> tuple[dict[str, str], dict[str, object], dict[tuple[str, int], int]]:
    """Independently reconstruct the old harness's open board + queue items from raw journal events."""
    board: dict[str, str] = {}
    queue: dict[str, object] = {}
    pr_to_tk: dict[tuple[str, int], int] = {}
    for r in rows:
        ev, d = r.get("event"), r.get("data") or {}
        if r.get("repo") and isinstance(r.get("pr"), int) and isinstance(r.get("ticket"), int):
            pr_to_tk[(r["repo"], r["pr"])] = r["ticket"]
        if ev == "alarm_raised" and isinstance(d.get("alarm"), str):
            board[d["alarm"]] = Path(str(d.get("board") or "")).name
        elif ev == "alarm_withdrawn" and isinstance(d.get("alarm"), str):
            board.pop(d["alarm"], None)
        elif ev == "board_cli" and isinstance(d.get("id"), str):
            if d.get("verb") == "raise":
                board[d["id"]] = "board_cli"
            elif d.get("verb") == "remove":
                board.pop(d["id"], None)
        elif ev == "decision_queued" and isinstance(r.get("item"), str):
            queue[r["item"]] = d.get("deadline")
        elif ev == "decision" and isinstance(d.get("subject"), str):
            queue.pop(d["subject"], None)
            board.pop(d["subject"], None)
        elif ev in ("decision_answered", "decision_cleared", "decision_expired", "decision_queue_cleared") and isinstance(r.get("item"), str):
            queue.pop(r["item"], None)
            board.pop(r["item"], None)
    return board, queue, pr_to_tk


def _ev(ts: float, event: str, **fields: object) -> dict[str, object]:
    data = fields.pop("data", {})
    row: dict[str, object] = {"v": 1, "ts": ts, "event": event, "actor": "test", "data": data}
    row.update(fields)
    return row


class V2AskConstraintsTests(unittest.TestCase):
    def test_stdlib_only_and_zero_io(self) -> None:
        source = ASK_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "coordinator.v2", "dataclasses", "math", "re", "types", "typing"}
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertLessEqual(imported, allowed, f"disallowed imports: {imported - allowed}")

        banned_calls = {"open", "exec", "eval", "__import__"}
        banned_attrs = {
            "write_text", "write_bytes", "read_text", "read_bytes",
            "unlink", "mkdir", "rmdir", "rename", "chmod", "system", "popen",
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, banned_calls, f"disallowed call: {node.func.id}")
            elif isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, banned_attrs, f"disallowed I/O attribute: {node.attr}")


class V2AskPolicyTests(unittest.TestCase):
    def test_dedup_once_per_decision_and_board_routing(self) -> None:
        stream = [
            _ev(100.0, "merge_held", repo=REPO_MO, pr=10, head=HEAD_A, data={"reason": "loop code hold"}),
            _ev(101.0, "decision_queued", item="prompt-merge-MO-10", kind="merge_hold", data={"default": "hold", "deadline": 900.0}),
            _ev(102.0, "alarm_raised", data={"alarm": "prompt-merge-MO-10", "group": "Coordinator"}),
            _ev(103.0, "approval_wait_started", data={"wait_id": "prompt-merge-MO-10", "owner": "shyam"}),
            _ev(104.0, "decision_queued", item=f"merge_hold:{REPO_MO}#10", kind="merge_hold", data={"default": "hold"}),
            _ev(105.0, "merge_held", repo=REPO_AT, pr=11, head=HEAD_A, data={"reason": "head moved"}),
            _ev(110.0, "decision_queued", item="lane-close-failed-SCR-538", kind="merge_hold", data={"default": "keep open"}),
            _ev(111.0, "close_failed", repo=REPO_AT, ticket=528, pr=538, head=HEAD_A, data={"check": "proof file"}),
            _ev(112.0, "alarm_raised", data={"alarm": "close-check-scrapers-528-538", "group": "Coordinator"}),
            _ev(120.0, "partial_merged", repo=REPO_MO, ticket=1911, pr=1922, head=HEAD_A),
            _ev(121.0, "alarm_raised", data={"alarm": "partial-mac-ops-1911-1922", "group": "Coordinator"}),
            _ev(122.0, "partial_merged", repo=REPO_MO, ticket=1911, pr=1924, head=HEAD_B),
            _ev(123.0, "alarm_raised", data={"alarm": "partial-mac-ops-1911-1924", "group": "Coordinator"}),
            _ev(130.0, "decision_queued", item="autocontinue-stuck:stalled=1,gate=2,waiting=cinejar-eas-signing",
                kind="merge_hold", data={"default": "hold", "deadline": 900.0}),
            _ev(131.0, "decision_queued", item="autocontinue-stuck:stalled=2,gate=4,waiting=cinejar-eas-signing",
                kind="merge_hold", data={"default": "hold", "deadline": 950.0}),
            # Operational IDs filtered identically across alarm_raised, decision_queued, board_cli
            _ev(140.0, "alarm_raised", data={"alarm": "factory-overnight-stall", "group": "Coordinator"}),
            _ev(141.0, "decision_queued", item="factory-watchdog", kind="custom_category", data={"default": "hold"}),
            _ev(142.0, "alarm_raised", data={"alarm": "tick-dead", "group": "Coordinator"}),
            _ev(143.0, "alarm_raised", data={"alarm": "herdr-build-MO-99", "group": "Coordinator"}),
            _ev(144.0, "alarm_raised", data={"alarm": "proof-MO-99", "group": "Coordinator"}),
            _ev(145.0, "board_cli", data={"verb": "raise", "id": "learner-fast-speed", "card": {"kind": "info", "title": "Advisory"}}),
            _ev(146.0, "board_cli", data={"verb": "raise", "id": "custom-info-card", "card": {"kind": "info", "title": "FYI"}}),
            # Arbitrary queued category normalized so emitted decision_raised replays with 0 unknowns
            _ev(150.0, "decision_queued", item="arbitrary-queued-item", kind="nonstandard_cat", data={"title": "Pick one", "default": "hold"}),
        ]
        res = ask.cards(stream, now=200.0)
        self.assertEqual(res.unknown, ())
        ids = [c.id for c in res]
        self.assertEqual(ids, [
            f"merge-hold:{REPO_MO}#10",
            f"close-failed:{REPO_AT}#528",
            f"partial:{REPO_MO}#1911",
            "autocontinue-stuck:waiting=cinejar-eas-signing",
            "arbitrary-queued-item",
        ])
        by_id = {c.id: c for c in res}
        self.assertEqual(by_id[f"merge-hold:{REPO_MO}#10"].board, "owner")
        self.assertEqual(by_id[f"merge-hold:{REPO_MO}#10"].owner, "t1j")
        self.assertIsInstance(by_id[f"merge-hold:{REPO_MO}#10"], Mapping)
        self.assertEqual(by_id[f"close-failed:{REPO_AT}#528"].board, "decisions")
        self.assertEqual(by_id[f"partial:{REPO_MO}#1911"].prs, (1922, 1924))
        self.assertEqual(by_id["arbitrary-queued-item"].category, "action")
        self.assertEqual(len(res.by_board["owner"]), 2)
        self.assertEqual(len(res.by_board["decisions"]), 3)
        self.assertGreaterEqual(len(res.deduped), 10)

        # Round-trip replay + idempotence: replaying emitted events produces 0 unknowns, same open cards, and 0 new events!
        replayed = ask.cards(res.events, now=200.0)
        self.assertEqual(replayed.unknown, ())
        self.assertEqual([c.id for c in replayed], ids)
        self.assertEqual(replayed.events, ())
        next_tick = ask.cards(list(stream) + list(res.events), now=200.0)
        self.assertEqual(next_tick.unknown, ())
        self.assertEqual([c.id for c in next_tick], ids)
        self.assertEqual(next_tick.events, ())

    def test_mid_wait_state_changes_deadline_precedence_and_edge_lifecycle(self) -> None:
        stream = [
            # 1. Delayed PASS for old head A must NOT withdraw round_cap on head B or rewind pr_head
            _ev(10.0, "pr_opened", repo=REPO_AT, pr=20, head=HEAD_A),
            _ev(11.0, "pr_updated", repo=REPO_AT, pr=20, head=HEAD_B),
            _ev(12.0, "round_cap", repo=REPO_AT, pr=20, head=HEAD_B, data={"reviews": 3}),
            _ev(13.0, "gate_verdict", repo=REPO_AT, pr=20, head=HEAD_A, data={"verdict": "PASS"}),
            # 2. Multi-alarm contributor tracking: withdrawing one alias leaves the card open while another contributor is active
            _ev(20.0, "alarm_raised", data={"alarm": "partial-mac-ops-1911-1922", "group": "Coordinator"}),
            _ev(21.0, "alarm_raised", data={"alarm": "partial-mac-ops-1911-1924", "group": "Coordinator"}),
            _ev(22.0, "alarm_withdrawn", data={"alarm": "partial-mac-ops-1911-1922", "reason": "healed"}),
            # 3. Late PR->ticket mapping must NOT resurrect an already-answered ticket decision
            _ev(30.0, "close_failed", repo=REPO_AT, ticket=528, pr=538, head=HEAD_A, data={"check": "scope"}),
            ask.answer_event(f"close-failed:{REPO_AT}#528", "keep open", ts=31.0),
            _ev(32.0, "decision_queued", item="lane-close-failed-SCR-539", kind="merge_hold", data={"default": "keep open"}),
            _ev(33.0, "merged", repo=REPO_AT, pr=539, ticket=528, head=HEAD_A, data={"verdict": "PASS"}),
            # 4. Event-time deadline expiry: human answer AT or AFTER deadline loses to default at deadline
            _ev(40.0, "decision_raised", item="exp-at-deadline", data={
                "subject": "exp-at-deadline", "category": "spend", "title": "Approve?",
                "default": "deny", "deadline": 100.0, "options": ["approve", "deny"],
            }),
            ask.answer_event("exp-at-deadline", "approve", ts=100.0),  # exact deadline -> default wins
            _ev(41.0, "decision_raised", item="ans-before-deadline", data={
                "subject": "ans-before-deadline", "category": "spend", "title": "Approve 2?",
                "default": "deny", "deadline": 100.0, "options": ["approve", "deny"],
            }),
            ask.answer_event("ans-before-deadline", "approve", ts=99.5),  # strictly before deadline -> human wins
            # 5. board_cli full lifecycle: raise with deadline -> patch owner/deadline -> remove -> explicit re-raise -> patch to info
            _ev(50.0, "board_cli", data={"verb": "raise", "id": "cli-card", "card": {
                "kind": "action", "title": "First", "default": "hold", "deadline": 500.0, "owner": "shyam",
            }}),
            _ev(51.0, "board_cli", data={"verb": "patch", "id": "cli-card", "card": {
                "title": "Patched", "owner": "t1j", "deadline": 600.0,
            }}),
            _ev(52.0, "board_cli", data={"verb": "remove", "id": "cli-card"}),
            _ev(53.0, "decision_queued", item="cli-card", kind="merge_hold", data={"default": "hold"}),  # stale dup stays suppressed
            _ev(54.0, "board_cli", data={"verb": "raise", "id": "cli-card", "card": {
                "kind": "action", "title": "Re-raised", "owner": "shyam",
            }}),
            _ev(55.0, "board_cli", data={"verb": "patch", "id": "cli-card", "card": {"kind": "info"}}),
        ]
        # After delayed PASS for old head A (index 4): round-cap for head B MUST remain open!
        r_head = ask.cards(stream[:4])
        self.assertEqual([c.id for c in r_head], [f"round-cap:{REPO_AT}#20"])
        self.assertEqual(r_head[0].head, HEAD_B)

        # After withdrawing partial-1922 while partial-1924 is still active: partial#1911 stays open with pr 1924!
        r_contrib = ask.cards(stream[:7])
        p_card = next(c for c in r_contrib if c.id == f"partial:{REPO_MO}#1911")
        self.assertEqual(p_card.prs, (1924,))
        self.assertEqual(p_card.legacy_ids, ("partial-mac-ops-1911-1924",))

        # After late PR->ticket mapping on answered #528: close-failed#528 stays closed (NOT resurrected!)
        r_settle = ask.cards(stream[:11])
        self.assertNotIn(f"close-failed:{REPO_AT}#528", {c.id for c in r_settle})

        # Before cli remove (stream[:17]): cli-card is patched to owner board (t1j) with deadline 600.0
        r_patch = ask.cards(stream[:17], now=200.0)
        cli_c = next(c for c in r_patch if c.id == "cli-card")
        self.assertEqual((cli_c.title, cli_c.board, cli_c.owner, cli_c.deadline), ("Patched", "owner", "t1j", 600.0))

        # After cli remove + stale decision_queued (stream[:19]): cli-card stays removed!
        self.assertNotIn("cli-card", {c.id for c in ask.cards(stream[:19], now=200.0)})

        # After explicit cli re-raise (stream[:20]): cli-card opens fresh!
        cli_re = next(c for c in ask.cards(stream[:20], now=200.0) if c.id == "cli-card")
        self.assertEqual((cli_re.title, cli_re.board), ("Re-raised", "decisions"))

        # Full stream: cli-card patched to info is withdrawn; exp-at-deadline expired at 100.0 (default="deny"), ans-before-deadline answered "approve"
        end = ask.cards(stream, now=200.0)
        self.assertEqual(end.unknown, ())
        self.assertNotIn("cli-card", {c.id for c in end})
        w_exp = next(w for w in end.withdrawn if w.id == "exp-at-deadline")
        self.assertEqual((w_exp.reason, w_exp.ts, w_exp.answer, w_exp.by), ("expired", 100.0, "deny", "default"))
        w_ans = next(w for w in end.withdrawn if w.id == "ans-before-deadline")
        self.assertEqual((w_ans.reason, w_ans.ts, w_ans.answer), ("answered", 99.5, "approve"))
        # Idempotent event emission: default expiry emits decision_answered once; already-recorded human answer is NOT re-emitted
        ans_evs = [e for e in end.events if e["event"] == "decision_answered"]
        self.assertEqual([e["item"] for e in ans_evs], ["exp-at-deadline"])
        self.assertEqual(ans_evs[0]["data"]["answer"], "deny")
        # Feeding end.events back yields 0 outstanding events
        res_next = ask.cards(list(stream) + list(end.events), now=200.0)
        self.assertEqual(res_next.events, ())

    def test_bad_inputs_unknown_shapes_and_partial_failure(self) -> None:
        mixed = [
            "not-a-dict",
            None,
            {"event": ""},
            {"event": "merge_held", "ts": True},
            {"event": "merge_held", "ts": -5.0, "repo": REPO_AT, "pr": 1, "data": {"reason": "hold"}},
            {"event": "merge_held", "ts": 10**400, "repo": REPO_AT, "pr": 1, "data": {"reason": "hold"}},
            {"event": "merge_held", "ts": float("nan")},
            {"event": "merge_held", "ts": 1.0, "data": "bad-data"},
            {"event": "mystery_future_event", "ts": 2.0, "data": {}},
            {"event": "decision_queued", "ts": 3.0, "item": [1, 2], "data": {}},
            {"event": "merge_held", "ts": 4.0, "repo": 123, "pr": 1, "data": {}},
            {"event": "merge_held", "ts": 5.0, "repo": REPO_AT, "pr": True, "data": {}},
            {"event": "partial_merged", "ts": 5.5, "repo": REPO_AT, "ticket": "9" * 5000, "pr": 1, "data": {}},
            {"event": "merge_held", "ts": 6.0, "repo": REPO_AT, "data": {"reason": "hold"}},
            {"event": "partial_merged", "ts": 7.0, "repo": REPO_AT, "pr": 9, "data": {}},
            {"event": "alarm_raised", "ts": 8.0, "data": {}},
            {"event": "board_cli", "ts": 9.0, "data": {"verb": ["raise"], "id": "x"}},
            {"event": "board_cli", "ts": 9.5, "data": {"verb": "raise", "id": "x", "card": {"deadline": -1}}},
            {"event": "approval_wait_started", "ts": 10.0, "data": {}},
            {"event": "decision", "ts": 11.0, "data": {"subject": "x"}},
            # Malformed decision_answered (blank, list, non-coordq missing answer) must NOT suppress card!
            _ev(11.1, "decision_raised", item="stay-open", data={"subject": "stay-open", "category": "spend", "title": "Stay?"}),
            {"event": "decision_answered", "ts": 11.2, "actor": "board", "item": "stay-open", "data": {"subject": "stay-open"}},
            {"event": "decision_answered", "ts": 11.3, "actor": "board", "item": "stay-open", "data": {"subject": "stay-open", "answer": "   "}},
            {"event": "decision_answered", "ts": 11.4, "actor": "board", "item": "stay-open", "data": {"subject": "stay-open", "answer": ["yes"]}},
            {"event": "decision_raised", "ts": 12.0, "item": "bad-cat", "data": {"category": ["spend"]}},
            {"event": "decision_raised", "ts": 13.0, "item": "bad-dl", "data": {"deadline": -5}},
            {"event": "decision_raised", "ts": 14.0, "item": "bad-opts", "data": {"options": [123]}},
            # Partial failure: valid events alongside 26 malformed rows still produce exact cards
            _ev(20.0, "merged", repo=REPO_AT, pr=88, ticket=80, head=HEAD_A, data={"verdict": "FAIL"}),
            _ev(21.0, "partial_merged", repo=REPO_AT, pr=88, ticket=80, head=HEAD_A),
        ]
        sink: list[dict] = []
        res = ask.cards(iter(mixed), now=100.0, unknown=sink)
        self.assertEqual([c.id for c in res], ["stay-open", f"partial:{REPO_AT}#80"])
        self.assertEqual(len(sink), 26)
        self.assertEqual(len(res.unknown), 26)
        reasons = {u["reason"] for u in sink}
        for expected in (
            "not_a_mapping", "missing_event", "bad_ts", "bad_data", "unknown_event", "bad_item",
            "bad_repo", "bad_target_id", "missing_required_fields", "missing_alarm_id",
            "bad_board_cli", "missing_wait_id", "bad_decision_payload",
        ):
            self.assertIn(expected, reasons)

        for bad_state, kwargs, exp_reason in (
            (None, {}, "bad_state"),
            ("raw-string", {}, "bad_state"),
            (42, {}, "bad_state"),
            ({"events": "not-iterable"}, {}, "bad_state"),
            ({"events": [], "now": "bad"}, {}, "bad_now"),
            ([], {"now": float("nan")}, "bad_now"),
            ([], {"now": True}, "bad_now"),
            ([], {"board": "unknown-board"}, "bad_board"),
        ):
            out = ask.cards(bad_state, **kwargs)
            self.assertEqual(list(out), [])
            self.assertEqual(out.unknown[0]["reason"], exp_reason)

        with self.assertRaises(ValueError):
            ask.raise_event({"id": ""}, ts=1.0)
        with self.assertRaises(ValueError):
            ask.answer_event("subj", "", ts=1.0)
        with self.assertRaises(ValueError):
            ask.answer_event("subj", "yes", ts=-1.0)

    def test_multi_value_repos_and_journal_state_contract(self) -> None:
        custom_repo = "shyamsivakumar/custom-app"
        state_map = {
            "now": 500.0,
            "repos": {custom_repo: {"key": "CST"}},
            "events": [
                _ev(100.0, "merge_held", repo=custom_repo, pr=5, head=HEAD_A, data={"reason": "manual"}),
                _ev(101.0, "decision_queued", item="manual-merge-CST-5", kind="merge_hold", data={"default": "hold"}),
                _ev(102.0, "partial_merged", repo=REPO_TR, ticket=166, pr=167, head=HEAD_A),
                _ev(103.0, "close_failed", repo=REPO_SRW, ticket=2878, pr=2879, head=HEAD_A, data={"check": "scope"}),
            ],
        }
        res_map = ask.cards(state_map)
        self.assertEqual([c.id for c in res_map], [
            f"merge-hold:{custom_repo}#5", f"partial:{REPO_TR}#166", f"close-failed:{REPO_SRW}#2878",
        ])
        self.assertEqual(len(res_map.deduped), 1)
        self.assertEqual(res_map.unknown, ())

        # Duck-typed JournalState contract (and live journal.state parity once coordinator/v2/journal.py #2109 lands)
        try:
            from coordinator.v2 import journal as v2_journal  # type: ignore[attr-defined]
        except ImportError:
            v2_journal = None
        if v2_journal is not None:
            raw_stream = [
                _ev(10.0, "round_cap", repo=REPO_AT, pr=759, head=HEAD_A, data={"reviews": 3}),
                _ev(11.0, "merge_held", repo=REPO_MO, pr=50, head=HEAD_A, data={"reason": "loop code hold"}),
                _ev(12.0, "decision", data={"subject": "prompt-merge-MO-50", "answer": "merge", "by": "shyam", "source": "cli"}),
                _ev(13.0, "partial_merged", repo=REPO_TR, ticket=166, pr=167, head=HEAD_A),
                _ev(14.0, "decision_queued", item="amp-credits", kind="spend", data={"title": "Top up?", "default": "local", "deadline": 900.0}),
            ]
            self.assertEqual(
                [c.id for c in ask.cards(raw_stream, now=100.0)],
                [c.id for c in ask.cards(v2_journal.state(raw_stream, now=100.0), now=100.0)],
            )

        @dataclass(frozen=True)
        class DuckPR:
            repo: str; pr: int; head: str | None = None; ticket: int | None = None
            gate: str | None = None; round_cap: bool = False; held_reason: str | None = None
            partial: bool = False; merged_ts: float | None = None; last_ts: float = 0.0

        @dataclass(frozen=True)
        class DuckTicket:
            repo: str; ticket: int; stage: str

        @dataclass(frozen=True)
        class DuckDecision:
            subject: str; status: str; title: str | None = None; default: str | None = None
            deadline: float | None = None; answer: str | None = None; by: str | None = None
            owner: str | None = None; since_ts: float = 0.0; resolved_ts: float | None = None

        @dataclass(frozen=True)
        class DuckJournalState:
            open_prs: dict; merged_prs: dict; closed_prs: dict; tickets: dict; decisions: dict; unknown: tuple = ()

        jst = DuckJournalState(
            open_prs={
                (REPO_AT, 759): DuckPR(REPO_AT, 759, head=HEAD_A, round_cap=True, last_ts=10.0),
                (REPO_MO, 50): DuckPR(REPO_MO, 50, head=HEAD_A, held_reason="loop code hold", last_ts=11.0),
                (REPO_AT, 51): DuckPR(REPO_AT, 51, head=HEAD_A, held_reason="head moved", last_ts=12.0),
            },
            merged_prs={
                (REPO_TR, 167): DuckPR(REPO_TR, 167, ticket=166, partial=True, gate="PASS", merged_ts=13.0),
                (REPO_MO, 1925): DuckPR(REPO_MO, 1925, ticket=1910, partial=True, gate="PASS", merged_ts=14.0),
            },
            closed_prs={(REPO_AT, 99): DuckPR(REPO_AT, 99)},
            tickets={(REPO_TR, 166): DuckTicket(REPO_TR, 166, "todo"), (REPO_MO, 1910): DuckTicket(REPO_MO, 1910, "closed")},
            decisions={
                "prompt-merge-MO-50": DuckDecision("prompt-merge-MO-50", "answered", answer="merge", by="shyam", resolved_ts=20.0),
                "amp-credits": DuckDecision("amp-credits", "pending", title="Top up Amp?", default="local", deadline=900.0, since_ts=15.0),
                "factory-watchdog": DuckDecision("factory-watchdog", "pending", since_ts=16.0),
            },
            unknown=({"reason": "upstream_err"},),
        )
        res_jst = ask.cards(jst, now=100.0)
        self.assertEqual([c.id for c in res_jst], [f"round-cap:{REPO_AT}#759", f"partial:{REPO_TR}#166", "amp-credits"])
        self.assertEqual(res_jst.unknown, ({"reason": "upstream_err"},))


@unittest.skipUnless(os.environ.get("V2_LIVE_JOURNAL") == "1", "reads the live journal, which gains new event kinds; run with V2_LIVE_JOURNAL=1")
class V2AskReplayRealJournalTests(unittest.TestCase):
    def _classify_legacy_vs_v2(self, slice_rows: list[dict], cutoff: float) -> tuple[ask.CardList, dict[str, int]]:
        lb, lq, pr_to_tk = _reconstruct_legacy_board(slice_rows)
        res = ask.cards(slice_rows, now=cutoff)
        v2_ids = {c.id for c in res}
        v2_legacy = {lid for c in res for lid in c.legacy_ids} | v2_ids
        w_by_id = {w.id: w.reason for w in res.withdrawn}
        d_by_legacy = {d.get("legacy_id"): d["reason"] for d in res.deduped if d.get("legacy_id")}
        repos = ask._RepoIndex()
        counts: collections.Counter[str] = collections.Counter()
        for raw_id in sorted(set(lb) | set(lq)):
            if not ask._is_eligible_subject(raw_id):
                counts["operational_or_info_excluded"] += 1
            elif raw_id in v2_legacy:
                counts["matched_in_v2"] += 1
            else:
                cid, _ = ask._canonical_subject(raw_id, repos, pr_to_tk)
                if cid in v2_ids:
                    counts["collapsed_duplicate"] += 1
                elif cid in w_by_id:
                    counts[f"withdrawn:{w_by_id[cid]}"] += 1
                elif raw_id in d_by_legacy:
                    counts[f"deduped:{d_by_legacy[raw_id]}"] += 1
                else:
                    counts[f"unexplained:{raw_id}"] += 1
        return res, dict(counts)

    def test_replay_2026_12_05_and_cumulative_reconciled_with_legacy(self) -> None:
        jpath = resolve_journal_path()
        self.assertTrue(jpath.is_file(), f"journal missing: {jpath}")
        all_rows = _load_journal(jpath)
        self.assertGreater(len(all_rows), 30000)

        # 1. Entire December journal parses with 0 unknown shapes
        full_res = ask.cards(all_rows)
        self.assertEqual(full_res.unknown, (), f"unexpected unknown shapes in events-2026-12.jsonl: {full_res.unknown[:5]}")

        # 2. Single-day 2026-12-05 real window [2026-12-05T00:00:00Z, 2026-12-06T00:00:00Z) excluding unisolated selftest leak
        d05 = _day_rows(all_rows, "2026-12-05")
        self.assertGreater(len(d05), 3000, "zero-witness 2026-12-05 replay is invalid")
        selftest_start, selftest_end = _utc_ts(2026, 12, 5, 5, 18, 45), _utc_ts(2026, 12, 5, 5, 19, 10)
        d05_real = [r for r in d05 if not (selftest_start <= r["ts"] <= selftest_end)]
        _, next_midnight = _day_bounds("2026-12-05")

        res, day_cls = self._classify_legacy_vs_v2(d05_real, next_midnight)
        self.assertEqual(res.unknown, ())
        # Every single one of the 28 reconstructed legacy open items on 2026-12-05 is accounted for (0 unexplained)
        self.assertEqual([k for k in day_cls if k.startswith("unexplained:")], [])
        self.assertEqual(day_cls, {
            "matched_in_v2": 21,
            "operational_or_info_excluded": 2,
            "withdrawn:moot_ticket_closed": 5,
        })
        # Check sequence lengths & exact ID multiplicities BEFORE dict conversion
        dec_list = [c.id for c in res.by_board["decisions"]]
        own_list = [c.id for c in res.by_board["owner"]]
        self.assertEqual(len(dec_list), 6)
        self.assertEqual(len(dec_list), len(set(dec_list)))
        self.assertEqual(len(own_list), 5)
        self.assertEqual(len(own_list), len(set(own_list)))
        self.assertEqual(sorted(dec_list), sorted([
            f"partial:{REPO_AT}#726", f"partial:{REPO_AT}#740", f"partial:{REPO_AT}#749",
            f"partial:{REPO_AT}#762", f"partial:{REPO_TR}#166", f"round-cap:{REPO_AT}#759",
        ]))
        self.assertEqual(sorted(own_list), sorted([
            f"partial:{REPO_MO}#1911", f"partial:{REPO_MO}#1912",
            f"merged-unreviewed:{REPO_MO}#1911", f"merged-unreviewed:{REPO_MO}#1912", f"merged-unreviewed:{REPO_MO}#1914",
        ]))
        owner_cards = {c.id: c for c in res.by_board["owner"]}
        self.assertEqual(owner_cards[f"partial:{REPO_MO}#1911"].prs, (1922, 1924))
        self.assertEqual(owner_cards[f"partial:{REPO_MO}#1912"].prs, (1930, 1934))
        self.assertEqual(owner_cards[f"merged-unreviewed:{REPO_MO}#1911"].prs, (1916, 1919, 1923))
        self.assertEqual(owner_cards[f"merged-unreviewed:{REPO_MO}#1912"].prs, (1917, 1928, 1929, 1931, 1932, 1933, 1935))
        self.assertEqual(owner_cards[f"merged-unreviewed:{REPO_MO}#1914"].prs, (1921,))

        # Mid-day prefix verification: mac-ops#1910 cards open at 21:30Z, withdrawn at 21:50Z after ticket_closed (21:49:33Z)
        t_2130, t_2150 = _utc_ts(2026, 12, 5, 21, 30, 0), _utc_ts(2026, 12, 5, 21, 50, 0)
        ids_2130 = {c.id for c in ask.cards([r for r in d05_real if r["ts"] <= t_2130], now=t_2130)}
        ids_2150 = {c.id for c in ask.cards([r for r in d05_real if r["ts"] <= t_2150], now=t_2150)}
        self.assertIn(f"partial:{REPO_MO}#1910", ids_2130)
        self.assertIn(f"merged-unreviewed:{REPO_MO}#1910", ids_2130)
        self.assertNotIn(f"partial:{REPO_MO}#1910", ids_2150)
        self.assertNotIn(f"merged-unreviewed:{REPO_MO}#1910", ids_2150)

        # 3. Cumulative 2026-12-01..2026-12-05 reconciliation against reconstructed legacy board (same starting state & cutoff)
        cum_real = [r for r in all_rows if isinstance(r.get("ts"), (int, float)) and r["ts"] < next_midnight and not (selftest_start <= r["ts"] <= selftest_end)]
        cum_res, cum_cls = self._classify_legacy_vs_v2(cum_real, next_midnight)
        self.assertEqual(cum_res.unknown, ())
        self.assertEqual([k for k in cum_cls if k.startswith("unexplained:")], [])
        self.assertEqual(sum(cum_cls.values()), 266)
        self.assertEqual(cum_cls["matched_in_v2"], 56)
        self.assertEqual(cum_cls["operational_or_info_excluded"], 13)
        self.assertEqual(cum_cls["deduped:already_moot_ticket_closed"], 24)
        self.assertEqual(cum_cls["withdrawn:expired"] + cum_cls["withdrawn:moot_merged"] + cum_cls["withdrawn:moot_ticket_closed"] + cum_cls["withdrawn:healed"], 173)
        # All open card IDs unique and zero cards open for tickets closed in the cumulative journal
        cum_ids = [c.id for c in cum_res]
        self.assertEqual(len(cum_ids), len(set(cum_ids)))
        closed_cum = {(r["repo"], r["ticket"]) for r in cum_real if r["event"] in ("ticket_closed", "issue_already_closed") and r.get("repo") and r.get("ticket")}
        for c in cum_res:
            if c.category in ("close_failed", "partial_ticket") and c.repo and c.ticket is not None:
                self.assertNotIn((c.repo, c.ticket), closed_cum)

        # 4. Raw 2026-12-05 (with leaked selftest): duplicated fixture PR #24 collapses to 1 card
        raw_res = ask.cards(d05, now=next_midnight)
        self.assertEqual(raw_res.unknown, ())
        self.assertEqual(sum(1 for c in raw_res if c.id == f"round-cap:{REPO_MO}#24"), 1)
        self.assertGreater(len(raw_res.deduped), len(res.deduped))

    def test_replay_2026_12_02_and_2026_12_03_collapses_old_duplicates(self) -> None:
        jpath = resolve_journal_path()
        all_rows = _load_journal(jpath)
        for day in ("2026-12-02", "2026-12-03"):
            drows = _day_rows(all_rows, day)
            _, next_midnight = _day_bounds(day)
            res = ask.cards(drows, now=next_midnight)
            self.assertEqual(res.unknown, ())
            old_raw_raises = sum(
                1 for r in drows
                if r["event"] in ("close_failed", "decision_queued")
                or (r["event"] == "alarm_raised" and str((r.get("data") or {}).get("alarm") or "").startswith(
                    ("close-check-", "lane-close-failed-", "prompt-merge-", "manual-merge-", "partial-", "design-note-", "lane-gate-rounds-")
                ))
            )
            self.assertEqual(len(res), len({c.id for c in res}))
            self.assertGreater(len(res.deduped), 20, f"{day}: expected substantial duplicate collapse")
            self.assertLess(len(res), old_raw_raises)
            ac_ids = [c.id for c in res if c.id.startswith("autocontinue-stuck")]
            self.assertEqual(len(ac_ids), len(set(ac_ids)))


if __name__ == "__main__":
    unittest.main()
