"""Proof tests and real journal replay for coordinator/v2/ask.py (Refs #2115)."""
from __future__ import annotations

import ast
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
REPO_AT = "shyamsivakumar/alpha-agent"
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


def _day_rows(rows: list[dict], day: str) -> list[dict]:
    y, m, d = (int(p) for p in day.split("-"))
    sod, eod = _utc_ts(y, m, d, 0, 0, 0), _utc_ts(y, m, d, 23, 59, 59)
    return [r for r in rows if isinstance(r.get("ts"), (int, float)) and sod <= r["ts"] <= eod]


def _ev(ts: float, event: str, **fields: object) -> dict[str, object]:
    data = fields.pop("data", {})
    row: dict[str, object] = {"v": 1, "ts": ts, "event": event, "actor": "test", "data": data}
    row.update(fields)
    return row


class V2AskConstraintsTests(unittest.TestCase):
    def test_stdlib_only_and_zero_io(self) -> None:
        source = ASK_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        allowed = {"__future__", "collections.abc", "dataclasses", "math", "re", "types", "typing"}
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
            # Same merge hold raised 5 different ways -> ONE canonical card on owner board (mac-ops)
            _ev(100.0, "merge_held", repo=REPO_MO, pr=10, head=HEAD_A, data={"reason": "loop code hold"}),
            _ev(101.0, "decision_queued", item="prompt-merge-MO-10", kind="merge_hold", data={"default": "hold", "deadline": 900.0}),
            _ev(102.0, "alarm_raised", data={"alarm": "prompt-merge-MO-10", "group": "Coordinator"}),
            _ev(103.0, "approval_wait_started", data={"wait_id": "prompt-merge-MO-10", "owner": "shyam"}),
            _ev(104.0, "decision_queued", item=f"merge_hold:{REPO_MO}#10", kind="merge_hold", data={"default": "hold"}),
            # Transient "head moved" never raises a decision card
            _ev(105.0, "merge_held", repo=REPO_AT, pr=11, head=HEAD_A, data={"reason": "head moved"}),
            # Close failure raised via lane-close-failed BEFORE close_failed + close-check -> ONE card on decisions board
            _ev(110.0, "decision_queued", item="lane-close-failed-AT-538", kind="merge_hold", data={"default": "keep open"}),
            _ev(111.0, "close_failed", repo=REPO_AT, ticket=528, pr=538, head=HEAD_A, data={"check": "proof file"}),
            _ev(112.0, "alarm_raised", data={"alarm": "close-check-alpha-agent-528-538", "group": "Coordinator"}),
            # Multiple partial PRs for one ticket -> ONE card with both PRs aggregated
            _ev(120.0, "partial_merged", repo=REPO_MO, ticket=1911, pr=1922, head=HEAD_A),
            _ev(121.0, "alarm_raised", data={"alarm": "partial-mac-ops-1911-1922", "group": "Coordinator"}),
            _ev(122.0, "partial_merged", repo=REPO_MO, ticket=1911, pr=1924, head=HEAD_B),
            _ev(123.0, "alarm_raised", data={"alarm": "partial-mac-ops-1911-1924", "group": "Coordinator"}),
            # Volatile autocontinue-stuck count churn -> ONE canonical card
            _ev(130.0, "decision_queued", item="autocontinue-stuck:stalled=1,gate=2,waiting=cinejar-eas-signing",
                kind="merge_hold", data={"default": "hold", "deadline": 900.0}),
            _ev(131.0, "decision_queued", item="autocontinue-stuck:stalled=2,gate=4,waiting=cinejar-eas-signing",
                kind="merge_hold", data={"default": "hold", "deadline": 950.0}),
            # Operational alarms and info cards -> ZERO decision cards
            _ev(140.0, "alarm_raised", data={"alarm": "factory-overnight-stall", "group": "Coordinator"}),
            _ev(141.0, "alarm_raised", data={"alarm": "factory-watchdog", "group": "Coordinator"}),
            _ev(142.0, "alarm_raised", data={"alarm": "tick-dead", "group": "Coordinator"}),
            _ev(143.0, "alarm_raised", data={"alarm": "herdr-build-MO-99", "group": "Coordinator"}),
            _ev(144.0, "alarm_raised", data={"alarm": "proof-MO-99", "group": "Coordinator"}),
            _ev(145.0, "board_cli", data={"verb": "raise", "id": "learner-fast-speed", "card": {"kind": "info", "title": "Advisory"}}),
            _ev(146.0, "board_cli", data={"verb": "raise", "id": "custom-info-card", "card": {"kind": "info", "title": "FYI"}}),
        ]
        res = ask.cards(stream, now=200.0)
        self.assertEqual(res.unknown, ())
        ids = [c.id for c in res]
        self.assertEqual(ids, [
            f"merge-hold:{REPO_MO}#10",
            f"close-failed:{REPO_AT}#528",
            f"partial:{REPO_MO}#1911",
            "autocontinue-stuck:waiting=cinejar-eas-signing",
        ])
        by_id = {c.id: c for c in res}
        self.assertEqual(by_id[f"merge-hold:{REPO_MO}#10"].board, "owner")
        self.assertEqual(by_id[f"merge-hold:{REPO_MO}#10"].owner, "t1j")
        self.assertIsInstance(by_id[f"merge-hold:{REPO_MO}#10"], Mapping)
        self.assertEqual(by_id[f"merge-hold:{REPO_MO}#10"]["id"], f"merge-hold:{REPO_MO}#10")
        self.assertEqual(by_id[f"close-failed:{REPO_AT}#528"].board, "decisions")
        self.assertEqual(by_id[f"close-failed:{REPO_AT}#528"].prs, (538,))
        self.assertEqual(by_id[f"partial:{REPO_MO}#1911"].prs, (1922, 1924))
        self.assertEqual(len(res.by_board["owner"]), 2)
        self.assertEqual(len(res.by_board["decisions"]), 2)
        self.assertEqual([c.id for c in ask.cards(stream, now=200.0, board="decisions")],
                         [f"close-failed:{REPO_AT}#528", "autocontinue-stuck:waiting=cinejar-eas-signing"])
        self.assertEqual([c.id for c in ask.cards(stream, now=200.0, board="owner")],
                         [f"merge-hold:{REPO_MO}#10", f"partial:{REPO_MO}#1911"])
        self.assertGreaterEqual(len(res.deduped), 10)

    def test_mid_wait_state_changes_answered_expired_and_moot(self) -> None:
        stream = [
            # 1. merge_hold -> head changes -> new merge_hold -> merged -> late duplicate stays suppressed
            _ev(10.0, "merge_held", repo=REPO_AT, pr=20, head=HEAD_A, data={"reason": "shyam review hold"}),
            _ev(11.0, "pr_updated", repo=REPO_AT, pr=20, head=HEAD_B),
            _ev(12.0, "merge_held", repo=REPO_AT, pr=20, head=HEAD_B, data={"reason": "shyam review hold"}),
            _ev(13.0, "gate_verdict", repo=REPO_AT, pr=20, head=HEAD_B, data={"verdict": "PASS"}),
            _ev(14.0, "merged", repo=REPO_AT, pr=20, head=HEAD_B, ticket=200, data={"verdict": "PASS"}),
            _ev(15.0, "decision_queued", item="manual-merge-AT-20", kind="merge_hold", data={"default": "hold"}),
            # 2. round_cap -> waived -> second round_cap -> PASS
            _ev(20.0, "round_cap", repo=REPO_AT, pr=21, head=HEAD_A, data={"reviews": 3}),
            _ev(21.0, "gate_cap_waived", repo=REPO_AT, pr=21, head=HEAD_A),
            _ev(22.0, "round_cap", repo=REPO_AT, pr=21, head=HEAD_B, data={"reviews": 4}),
            _ev(23.0, "gate_verdict", repo=REPO_AT, pr=21, head=HEAD_B, data={"verdict": "PASS"}),
            # 3. round_cap explicitly answered -> repeated round_cap without waiver stays quiet
            _ev(30.0, "round_cap", repo=REPO_AT, pr=22, head=HEAD_A, data={"reviews": 3}),
            ask.answer_event(f"round-cap:{REPO_AT}#22", "close", ts=31.0),
            _ev(32.0, "round_cap", repo=REPO_AT, pr=22, head=HEAD_A, data={"reviews": 3}),
            # 4. partial + unreviewed merges -> ticket_closed withdraws both; late raise ignored
            _ev(40.0, "merged", repo=REPO_MO, pr=30, ticket=300, head=HEAD_A, data={"verdict": "FAIL"}),
            _ev(41.0, "partial_merged", repo=REPO_MO, pr=31, ticket=300, head=HEAD_B),
            _ev(42.0, "ticket_closed", repo=REPO_MO, ticket=300, pr=32),
            _ev(43.0, "alarm_raised", data={"alarm": "partial-mac-ops-300-31", "group": "Coordinator"}),
            # 5. explicit decision_raised with deadline -> open before deadline, expired with default at deadline
            _ev(50.0, "decision_raised", item="amp-megawatt-limit", data={
                "subject": "amp-megawatt-limit", "category": "spend", "title": "Top up Amp credits?",
                "why": "Monthly limit hit.", "default": "route-local", "deadline": 500.0,
                "options": ["route-local", "top-up"],
            }),
            # 6. approval_wait_started -> ended
            _ev(60.0, "approval_wait_started", data={"wait_id": "deploy-prod", "owner": "shyam"}),
            _ev(61.0, "approval_wait_ended", data={"wait_id": "deploy-prod"}),
            # 7. board_cli raise -> patch -> remove
            _ev(70.0, "board_cli", data={"verb": "raise", "id": "gate-keep-fixing-reader",
                                         "card": {"kind": "action", "title": "Old title", "options": [{"label": "fix"}]}}),
            _ev(71.0, "board_cli", data={"verb": "patch", "id": "gate-keep-fixing-reader",
                                         "card": {"title": "New title", "options": ["fix", "leave"]}}),
            _ev(72.0, "board_cli", data={"verb": "remove", "id": "gate-keep-fixing-reader"}),
            # 8. experiment_needs_click -> promoted
            _ev(80.0, "experiment_needs_click", data={"experiment": "exp-gate-v2"}),
            _ev(81.0, "experiment_promoted", data={"experiment": "exp-gate-v2"}),
        ]
        # Prefix checks mid-wait
        self.assertEqual([c.id for c in ask.cards(stream[:1])], [f"merge-hold:{REPO_AT}#20"])
        self.assertEqual([c.id for c in ask.cards(stream[:2])], [])  # head changed -> moot
        self.assertEqual([c.id for c in ask.cards(stream[:3])], [f"merge-hold:{REPO_AT}#20"])
        self.assertEqual([c.id for c in ask.cards(stream[:6])], [])  # merged + late dup suppressed
        self.assertEqual([c.id for c in ask.cards(stream[:7])], [f"round-cap:{REPO_AT}#21"])
        self.assertEqual([c.id for c in ask.cards(stream[:8])], [])  # waived
        self.assertEqual([c.id for c in ask.cards(stream[:9])], [f"round-cap:{REPO_AT}#21"])
        self.assertEqual([c.id for c in ask.cards(stream[:10])], [])  # gate PASS
        self.assertEqual([c.id for c in ask.cards(stream[:13])], [])  # answered stays quiet
        self.assertEqual([c.id for c in ask.cards(stream[:15])],
                         [f"merged-unreviewed:{REPO_MO}#300", f"partial:{REPO_MO}#300"])
        self.assertEqual([c.id for c in ask.cards(stream[:17])], [])  # ticket closed
        # Before deadline: amp-megawatt-limit open; board_cli patched visible before remove
        mid_patch = ask.cards(stream[:22], now=400.0)
        by_id = {c.id: c for c in mid_patch}
        self.assertEqual(set(by_id), {"amp-megawatt-limit", "gate-keep-fixing-reader"})
        self.assertEqual(by_id["gate-keep-fixing-reader"].title, "New title")
        self.assertEqual(by_id["gate-keep-fixing-reader"].options, ("fix", "leave"))
        self.assertIn("options", by_id["amp-megawatt-limit"].to_board_dict())
        # Full stream at now=500.0: amp-megawatt-limit expires with default="route-local"
        end = ask.cards(stream, now=500.0)
        self.assertEqual(list(end), [])
        self.assertEqual(end.unknown, ())
        exp_w = [w for w in end.withdrawn if w.id == "amp-megawatt-limit"]
        self.assertEqual(len(exp_w), 1)
        self.assertEqual((exp_w[0].reason, exp_w[0].answer, exp_w[0].by), ("expired", "route-local", "default"))
        self.assertTrue(any(e["event"] == "decision_answered" and e["item"] == "amp-megawatt-limit"
                            and e["data"]["answer"] == "route-local" for e in end.events))

    def test_bad_inputs_unknown_shapes_and_partial_failure(self) -> None:
        mixed = [
            "not-a-dict",
            None,
            {"event": ""},
            {"event": "merge_held", "ts": True},
            {"event": "merge_held", "ts": float("nan")},
            {"event": "merge_held", "ts": 1.0, "data": "bad-data"},
            {"event": "mystery_future_event", "ts": 2.0, "data": {}},
            {"event": "decision_queued", "ts": 3.0, "item": [1, 2], "data": {}},
            {"event": "merge_held", "ts": 4.0, "repo": 123, "pr": 1, "data": {}},
            {"event": "merge_held", "ts": 5.0, "repo": REPO_AT, "pr": True, "data": {}},
            {"event": "merge_held", "ts": 6.0, "repo": REPO_AT, "data": {"reason": "hold"}},
            {"event": "partial_merged", "ts": 7.0, "repo": REPO_AT, "pr": 9, "data": {}},
            {"event": "alarm_raised", "ts": 8.0, "data": {}},
            {"event": "board_cli", "ts": 9.0, "data": {"verb": ["raise"], "id": "x"}},
            {"event": "approval_wait_started", "ts": 10.0, "data": {}},
            {"event": "decision", "ts": 11.0, "data": {"subject": "x"}},
            {"event": "decision_raised", "ts": 12.0, "item": "bad-cat", "data": {"category": ["spend"]}},
            {"event": "decision_raised", "ts": 13.0, "item": "bad-dl", "data": {"deadline": -5}},
            {"event": "decision_raised", "ts": 14.0, "item": "bad-opts", "data": {"options": [123]}},
            # Partial failure: valid events alongside 19 malformed rows still produce exact cards!
            _ev(20.0, "merged", repo=REPO_AT, pr=88, ticket=80, head=HEAD_A, data={"verdict": "FAIL"}),
            # partial_merged for same PR supersedes merged-unreviewed for PR 88 and opens partial:alpha-agent#80
            _ev(21.0, "partial_merged", repo=REPO_AT, pr=88, ticket=80, head=HEAD_A),
            _ev(22.0, "decision_raised", item="valid-spend", data={
                "subject": "valid-spend", "category": "spend", "title": "Approve spend?", "default": "deny", "deadline": 900.0,
            }),
        ]
        sink: list[dict] = []
        res = ask.cards(iter(mixed), now=100.0, unknown=sink)
        self.assertEqual([c.id for c in res], [f"partial:{REPO_AT}#80", "valid-spend"])
        self.assertEqual(len(sink), 19)
        self.assertEqual(len(res.unknown), 19)
        reasons = {u["reason"] for u in sink}
        for expected in (
            "not_a_mapping", "missing_event", "bad_ts", "bad_data", "unknown_event", "bad_item",
            "bad_repo", "bad_target_id", "missing_required_fields", "missing_alarm_id",
            "bad_board_cli", "missing_wait_id", "bad_decision_payload",
        ):
            self.assertIn(expected, reasons)

        # Bad caller state / args fail safe without raising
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

    def test_multi_value_repos_and_journal_state_interop(self) -> None:
        # 1. Multi-value mapping state with custom repo registry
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

        # 2. Duck-typed JournalState interop (matching coordinator/v2/journal.py views)
        @dataclass(frozen=True)
        class FakePR:
            repo: str; pr: int; head: str | None = None; ticket: int | None = None
            gate: str | None = None; round_cap: bool = False; held_reason: str | None = None
            partial: bool = False; merged_ts: float | None = None; last_ts: float = 0.0

        @dataclass(frozen=True)
        class FakeTicket:
            repo: str; ticket: int; stage: str

        @dataclass(frozen=True)
        class FakeDecision:
            subject: str; status: str; title: str | None = None; default: str | None = None
            deadline: float | None = None; answer: str | None = None; by: str | None = None
            owner: str | None = None; since_ts: float = 0.0; resolved_ts: float | None = None

        @dataclass(frozen=True)
        class FakeJournalState:
            open_prs: dict; merged_prs: dict; closed_prs: dict; tickets: dict; decisions: dict; unknown: tuple = ()

        jst = FakeJournalState(
            open_prs={
                (REPO_AT, 759): FakePR(REPO_AT, 759, head=HEAD_A, round_cap=True, last_ts=10.0),
                (REPO_MO, 50): FakePR(REPO_MO, 50, head=HEAD_A, held_reason="loop code hold", last_ts=11.0),
                (REPO_AT, 51): FakePR(REPO_AT, 51, head=HEAD_A, held_reason="head moved", last_ts=12.0),
            },
            merged_prs={
                (REPO_TR, 167): FakePR(REPO_TR, 167, ticket=166, partial=True, gate="PASS", merged_ts=13.0),
                (REPO_MO, 1925): FakePR(REPO_MO, 1925, ticket=1910, partial=True, gate="PASS", merged_ts=14.0),
            },
            closed_prs={(REPO_AT, 99): FakePR(REPO_AT, 99)},
            tickets={
                (REPO_TR, 166): FakeTicket(REPO_TR, 166, "todo"),
                (REPO_MO, 1910): FakeTicket(REPO_MO, 1910, "closed"),
            },
            decisions={
                "prompt-merge-MO-50": FakeDecision("prompt-merge-MO-50", "answered", answer="merge", by="shyam", resolved_ts=20.0),
                "amp-credits": FakeDecision("amp-credits", "pending", title="Top up Amp?", default="local", deadline=900.0, since_ts=15.0),
                "factory-watchdog": FakeDecision("factory-watchdog", "pending", since_ts=16.0),
            },
            unknown=({"reason": "upstream_err"},),
        )
        res_jst = ask.cards(jst, now=100.0)
        # MO-50 answered -> withdrawn; AT-51 head moved -> skipped; MO-1910 closed -> moot; factory-watchdog -> operational skipped
        self.assertEqual([c.id for c in res_jst], [f"round-cap:{REPO_AT}#759", f"partial:{REPO_TR}#166", "amp-credits"])
        self.assertEqual(res_jst.unknown, ({"reason": "upstream_err"},))


class V2AskReplayRealJournalTests(unittest.TestCase):
    def test_replay_2026_12_05_real_decisions_and_no_duplicates(self) -> None:
        jpath = resolve_journal_path()
        self.assertTrue(jpath.is_file(), f"journal missing: {jpath}")
        all_rows = _load_journal(jpath)
        self.assertGreater(len(all_rows), 30000)

        # 1. Entire December journal parses with 0 unknown shapes
        full_res = ask.cards(all_rows)
        self.assertEqual(full_res.unknown, (), f"unexpected unknown shapes in events-2026-12.jsonl: {full_res.unknown[:5]}")

        # 2. 2026-12-05 replay (real events, excluding unisolated selftest leak 05:18:45Z..05:19:10Z)
        d05 = _day_rows(all_rows, "2026-12-05")
        self.assertGreater(len(d05), 3000, "zero-witness 2026-12-05 replay is invalid")
        selftest_start, selftest_end = _utc_ts(2026, 12, 5, 5, 18, 45), _utc_ts(2026, 12, 5, 5, 19, 10)
        d05_real = [r for r in d05 if not (selftest_start <= r["ts"] <= selftest_end)]
        eod05 = _utc_ts(2026, 12, 5, 23, 59, 59)

        res = ask.cards(d05_real, now=eod05)
        self.assertEqual(res.unknown, ())

        # Exact 6 open Shyam decisions on decisions.json board
        decisions_ids = sorted(c.id for c in res.by_board["decisions"])
        self.assertEqual(decisions_ids, sorted([
            f"partial:{REPO_AT}#726",
            f"partial:{REPO_AT}#740",
            f"partial:{REPO_AT}#749",
            f"partial:{REPO_AT}#762",
            f"partial:{REPO_TR}#166",
            f"round-cap:{REPO_AT}#759",
        ]))

        # Exact 5 open owner decisions on mac-ops-owner.json board (1 per ticket, zero per-PR duplicates, zero moot closed tickets)
        owner_cards = {c.id: c for c in res.by_board["owner"]}
        self.assertEqual(sorted(owner_cards), sorted([
            f"partial:{REPO_MO}#1911",
            f"partial:{REPO_MO}#1912",
            f"merged-unreviewed:{REPO_MO}#1911",
            f"merged-unreviewed:{REPO_MO}#1912",
            f"merged-unreviewed:{REPO_MO}#1914",
        ]))
        self.assertEqual(owner_cards[f"partial:{REPO_MO}#1911"].prs, (1922, 1924))
        self.assertEqual(owner_cards[f"partial:{REPO_MO}#1912"].prs, (1930, 1934))
        self.assertEqual(owner_cards[f"merged-unreviewed:{REPO_MO}#1911"].prs, (1916, 1919, 1923))
        self.assertEqual(owner_cards[f"merged-unreviewed:{REPO_MO}#1912"].prs, (1917, 1928, 1929, 1931, 1932, 1933, 1935))
        self.assertEqual(owner_cards[f"merged-unreviewed:{REPO_MO}#1914"].prs, (1921,))

        # Moot cards closed on 2026-12-05 (mac-ops#1910 closed 21:49:33Z, mac-ops#1913 closed 23:47:19Z) are withdrawn
        withdrawn_map = {w.id: w.reason for w in res.withdrawn}
        self.assertEqual(withdrawn_map.get(f"partial:{REPO_MO}#1910"), "moot_ticket_closed")
        self.assertEqual(withdrawn_map.get(f"merged-unreviewed:{REPO_MO}#1910"), "moot_ticket_closed")
        self.assertEqual(withdrawn_map.get(f"merged-unreviewed:{REPO_MO}#1913"), "moot_ticket_closed")
        for waived_pr in (731, 756):
            self.assertIn(f"round-cap:{REPO_AT}#{waived_pr}", withdrawn_map)
        self.assertEqual(withdrawn_map.get(f"round-cap:{REPO_AT}#751"), "moot_gate_pass")
        for closed_mo_pr in (1887, 1895, 1896, 1898):
            self.assertEqual(withdrawn_map.get(f"round-cap:{REPO_MO}#{closed_mo_pr}"), "healed")

        # Zero operational/transient alarms leak into decision cards
        all_card_ids = {c.id for c in res}
        for noise in ("factory-overnight-stall", "factory-zero-merge", "factory-watchdog", "tick-dead",
                      "harness-watchdog-stale", "learner-fast-speed", "herdr-build-MO-1918", "proof-MO-1917"):
            self.assertNotIn(noise, all_card_ids)

        # Mid-day prefix verification: mac-ops#1910 cards exist at 21:30Z and vanish at 21:50Z after ticket_closed (21:49:33Z)
        t_2130, t_2150 = _utc_ts(2026, 12, 5, 21, 30, 0), _utc_ts(2026, 12, 5, 21, 50, 0)
        ids_2130 = {c.id for c in ask.cards([r for r in d05_real if r["ts"] <= t_2130], now=t_2130)}
        ids_2150 = {c.id for c in ask.cards([r for r in d05_real if r["ts"] <= t_2150], now=t_2150)}
        self.assertIn(f"partial:{REPO_MO}#1910", ids_2130)
        self.assertIn(f"merged-unreviewed:{REPO_MO}#1910", ids_2130)
        self.assertNotIn(f"partial:{REPO_MO}#1910", ids_2150)
        self.assertNotIn(f"merged-unreviewed:{REPO_MO}#1910", ids_2150)

        # Raw 2026-12-05 (with leaked selftest): even duplicated fixture PR #24 collapses to 1 card
        raw_res = ask.cards(d05, now=eod05)
        self.assertEqual(raw_res.unknown, ())
        pr24_cards = [c for c in raw_res if c.id == f"round-cap:{REPO_MO}#24"]
        self.assertEqual(len(pr24_cards), 1)
        self.assertGreater(len(raw_res.deduped), len(res.deduped))

    def test_replay_2026_12_02_and_2026_12_03_collapses_old_duplicates(self) -> None:
        jpath = resolve_journal_path()
        all_rows = _load_journal(jpath)
        for day in ("2026-12-02", "2026-12-03"):
            drows = _day_rows(all_rows, day)
            res = ask.cards(drows)
            self.assertEqual(res.unknown, ())
            # Old harness emitted both close-check-* AND lane-close-failed-* + dozens of autocontinue-stuck:* variants
            old_raw_raises = sum(
                1 for r in drows
                if r["event"] in ("close_failed", "decision_queued")
                or (r["event"] == "alarm_raised" and str((r.get("data") or {}).get("alarm") or "").startswith(
                    ("close-check-", "lane-close-failed-", "prompt-merge-", "manual-merge-", "partial-", "design-note-", "lane-gate-rounds-")
                ))
            )
            # Every card ID is unique and dedups strictly exceed 0 on both days
            self.assertEqual(len(res), len({c.id for c in res}))
            self.assertGreater(len(res.deduped), 20, f"{day}: expected substantial duplicate collapse")
            self.assertLess(len(res), old_raw_raises)
            # No duplicate autocontinue-stuck cards for the same waiting blocker
            ac_ids = [c.id for c in res if c.id.startswith("autocontinue-stuck")]
            self.assertEqual(len(ac_ids), len(set(ac_ids)))
            # No close-failed card still open for a ticket closed that same day
            closed_tks = {(r["repo"], r["ticket"]) for r in drows if r["event"] in ("ticket_closed", "issue_already_closed") and r.get("repo") and r.get("ticket")}
            for c in res:
                if c.category in ("close_failed", "partial_ticket") and c.repo and c.ticket is not None:
                    self.assertNotIn((c.repo, c.ticket), closed_tks)


if __name__ == "__main__":
    unittest.main()
