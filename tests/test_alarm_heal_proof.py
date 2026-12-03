from unittest import mock
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
OVERNIGHT = ROOT / "coordinator" / "overnight"
BIN = ROOT / "coordinator" / "bin"
for _path in (OVERNIGHT, BIN):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import alarms  # noqa: E402


def read_journal(journal_dir):
    rows = []
    for path in sorted(Path(journal_dir).glob("events-*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def alarm_rows(journal_dir):
    return [
        row for row in read_journal(journal_dir)
        if row.get("event") in ("alarm_raised", "alarm_withdrawn")
    ]


class AlarmHealProofTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="alarm-heal-proof-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.jdir = self.root / "journal"
        self.jdir.mkdir()
        self.board = self.root / "decisions.json"
        self.owner = self.root / "mac-ops-owner.json"
        self.mute = self.root / "mute-state.json"
        self.board.write_text(json.dumps({"items": []}))
        self._env = patch.dict(
            os.environ,
            {
                "COORD_JOURNAL_DIR": str(self.jdir),
                "COORD_INBOX_HOOK": "off",
                "COORDINATOR_DECISIONS": str(self.board),
                "COORDINATOR_OWNER_BOARD": str(self.owner),
            },
        )
        self._env.start()
        self.addCleanup(self._env.stop)
        self._mute = patch.object(alarms, "MUTE_PATH", str(self.mute))
        self._mute.start()
        self.addCleanup(self._mute.stop)

    def _item(self, alarm_id, cause, group="Coordinator", title=None):
        return {
            "id": alarm_id,
            "group": group,
            "kind": "action",
            "title": title or f"{alarm_id}: {cause}",
            "cause": alarms.cause_of(cause),
            "why": cause,
        }

    def test_raise_hold_heal_come_back_board_update(self):
        """Raise, hold for several passes, heal, come back: 2 raises and 1 heal."""
        aid = "lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-1867"
        self.assertEqual(
            alarms.board_update(self.board, aid, "raise", self._item(aid, "head aaa11111")),
            "wrote",
        )
        # Hold across repeated passes including display-text / head drift while open.
        self.assertEqual(
            alarms.board_update(self.board, aid, "raise", self._item(aid, "head aaa11111")),
            "wrote",
        )
        self.assertEqual(
            alarms.board_update(self.board, aid, "raise", self._item(aid, "head bbb22222")),
            "wrote",
        )
        self.assertEqual(
            alarms.board_update(self.board, aid, "raise", self._item(aid, "head ccc33333")),
            "wrote",
        )
        items = json.loads(self.board.read_text())["items"]
        self.assertEqual([i["id"] for i in items], [aid])
        self.assertEqual(items[0]["cause"], "head ccc33333")

        # First healthy pass heals and removes from board.
        self.assertEqual(alarms.board_update(self.board, aid, "remove"), "wrote")
        self.assertEqual(json.loads(self.board.read_text())["items"], [])
        # Subsequent healthy pass emits no duplicate heal.
        self.assertEqual(alarms.board_update(self.board, aid, "remove"), "wrote")

        # Incident comes back -> raises a second time.
        self.assertEqual(
            alarms.board_update(self.board, aid, "raise", self._item(aid, "head ddd44444")),
            "wrote",
        )

        rows = alarm_rows(self.jdir)
        self.assertEqual(
            [r["event"] for r in rows],
            ["alarm_raised", "alarm_withdrawn", "alarm_raised"],
        )
        healed = rows[1]["data"]
        self.assertTrue(healed.get("healed"), f"heal event missing healed=True: {healed}")
        self.assertEqual(healed.get("reason"), "healed")

    def test_watchdog_same_cause_suppresses_and_new_subcause_pages(self):
        """Watchdog suppresses same/subset failures while open, but pages on a genuinely new job/exit failure."""
        aid = "factory-watchdog"
        self.assertEqual(
            alarms.board_update(
                self.board, aid, "raise", self._item(aid, "gatekeep silent 200 min (limit 120)")
            ),
            "wrote",
        )
        # Same silence aging does not re-raise.
        self.assertEqual(
            alarms.board_update(
                self.board, aid, "raise", self._item(aid, "gatekeep silent 261 min (limit 120)")
            ),
            "wrote",
        )
        # A genuinely new failure (different job / exit code) pages even though the card is open.
        self.assertEqual(
            alarms.board_update(
                self.board,
                aid,
                "raise",
                self._item(aid, "gatekeep silent 270 min (limit 120); lanes failing (last exit code 2)"),
            ),
            "wrote",
        )
        # Partial recovery (subset of already-open failures) does not re-raise.
        self.assertEqual(
            alarms.board_update(
                self.board, aid, "raise", self._item(aid, "lanes failing (last exit code 2)")
            ),
            "wrote",
        )
        # Another new failure after lanes recovers DOES page.
        self.assertEqual(
            alarms.board_update(
                self.board, aid, "raise", self._item(aid, "tick failing (last exit code 78)")
            ),
            "wrote",
        )
        # Full heal clears board and journals healed=True.
        self.assertEqual(alarms.board_update(self.board, aid, "remove"), "wrote")
        self.assertEqual(json.loads(self.board.read_text())["items"], [])

        rows = alarm_rows(self.jdir)
        self.assertEqual(
            [r["event"] for r in rows],
            ["alarm_raised", "alarm_raised", "alarm_raised", "alarm_withdrawn"],
        )
        self.assertTrue(rows[-1]["data"].get("healed"))

    def test_acked_outage_does_not_repage_on_expiry_and_heals_while_muted(self):
        """Ack quiet tick does not emit a fake heal; mute expiry restores card without re-paging; heal journals once."""
        aid = "factory-watchdog"
        cause = "gatekeep failing (last exit code 1)"
        t0 = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.timezone.utc)

        def run_pass(at):
            class Clock(dt.datetime):
                @classmethod
                def now(cls, tz=None):
                    return at

            with patch.object(dt, "datetime", Clock):
                return alarms.decide_and_publish(
                    aid,
                    cause,
                    lambda a: None
                    if alarms.board_update(
                        self.board,
                        aid,
                        "raise" if a in ("raise", "unchecked") else "remove",
                        self._item(aid, cause) if a in ("raise", "unchecked") else None,
                    )
                    == "wrote"
                    else "failed",
                )

        # 1. Initial raise pages once.
        self.assertEqual(run_pass(t0), "raise")
        self.assertEqual([r["event"] for r in alarm_rows(self.jdir)], ["alarm_raised"])

        # 2. Ack + quiet pass removes card without emitting alarm_withdrawn (no false heal / inbox gen bump).
        class AckClock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return t0 + dt.timedelta(minutes=5)

        with patch.object(dt, "datetime", AckClock), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(alarms.main(["ack", aid, cause]), 0)
        self.assertEqual(run_pass(t0 + dt.timedelta(minutes=6)), "quiet")
        self.assertEqual(json.loads(self.board.read_text())["items"], [])
        self.assertEqual([r["event"] for r in alarm_rows(self.jdir)], ["alarm_raised"])

        # 3. Mute expires after 4h while outage is still continuous: card returns, NO second alarm_raised.
        self.assertEqual(run_pass(t0 + dt.timedelta(hours=4, minutes=10)), "raise")
        self.assertEqual([i["id"] for i in json.loads(self.board.read_text())["items"]], [aid])
        self.assertEqual([r["event"] for r in alarm_rows(self.jdir)], ["alarm_raised"])

        # 4. Ack again (card leaves board), then incident heals WHILE muted -> journals 1 heal!
        class AckClock2(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return t0 + dt.timedelta(hours=4, minutes=12)

        with patch.object(dt, "datetime", AckClock2), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(alarms.main(["ack", aid, cause]), 0)
        self.assertEqual(run_pass(t0 + dt.timedelta(hours=4, minutes=13)), "quiet")
        self.assertEqual(json.loads(self.board.read_text())["items"], [])
        alarms.forget_and_save(aid, lambda: alarms.board_update(self.board, aid, "remove"))
        # Second healthy pass emits no duplicate heal.
        alarms.forget_and_save(aid, lambda: alarms.board_update(self.board, aid, "remove"))

        # 5. After 4h mute expires and incident comes back -> raises a 2nd time!
        self.assertEqual(run_pass(t0 + dt.timedelta(hours=9)), "raise")

        rows = alarm_rows(self.jdir)
        self.assertEqual(
            [r["event"] for r in rows],
            ["alarm_raised", "alarm_withdrawn", "alarm_raised"],
        )
        self.assertTrue(rows[1]["data"].get("healed"))

    def test_failed_first_publish_on_unreadable_board_still_pages_on_recovery(self):
        """Major 1: if first publish fails on an unreadable board, recovery still emits the first alarm_raised."""
        aid = "factory-watchdog"
        cause = "gatekeep failing (last exit code 1)"

        def publish_once():
            return alarms.decide_and_publish(
                aid,
                cause,
                lambda a: None
                if alarms.board_update(
                    self.board,
                    aid,
                    "raise" if a in ("raise", "unchecked") else "remove",
                    self._item(aid, cause) if a in ("raise", "unchecked") else None,
                )
                == "wrote"
                else "failed",
            )

        # Pass 1: board is unreadable -> publish fails, no alarm_raised, not marked paged.
        self.board.write_text("{corrupt")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(publish_once(), "failed")
        self.assertIn("board unreadable", stderr.getvalue())
        self.assertEqual(alarm_rows(self.jdir), [])

        # If it heals before ever paging, no phantom heal is journaled.
        self.board.write_text(json.dumps({"items": []}))
        alarms.forget_and_save(aid, lambda: alarms.board_update(self.board, aid, "remove"))
        self.assertEqual(alarm_rows(self.jdir), [])

        # Re-trigger failure on unreadable board, then recover -> MUST emit the first alarm_raised!
        self.board.write_text("{corrupt")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(publish_once(), "failed")
        self.board.write_text(json.dumps({"items": []}))
        self.assertEqual(publish_once(), "raise")
        self.assertEqual([i["id"] for i in json.loads(self.board.read_text())["items"]], [aid])
        self.assertEqual([r["event"] for r in alarm_rows(self.jdir)], ["alarm_raised"])

        # Subsequent hold pass does not re-page; heal emits 1 heal.
        self.assertEqual(publish_once(), "raise")
        alarms.forget_and_save(aid, lambda: alarms.board_update(self.board, aid, "remove"))
        rows = alarm_rows(self.jdir)
        self.assertEqual([r["event"] for r in rows], ["alarm_raised", "alarm_withdrawn"])
        self.assertTrue(rows[1]["data"].get("healed"))

    def test_cause_drift_across_ack_mute_does_not_repage_and_direct_heal_resets(self):
        """Round 2 Major: cause drift across ack mute does not re-page one continuous outage; heal resets paged state."""
        aid = "factory-overnight-stall"
        cause_a = "no board progress for 3 ticks | stalled: repo#1"
        cause_b = "no board progress for 4 ticks | stalled: repo#1, repo#2"
        cause_c = "no board progress for 3 ticks | stalled: repo#3"

        def publish_stall(cause):
            return alarms.decide_and_publish(
                aid,
                cause,
                lambda a: None
                if alarms.route_update(
                    self.board,
                    aid,
                    "raise" if a in ("raise", "unchecked") else "remove",
                    self._item(aid, cause) if a in ("raise", "unchecked") else None,
                )
                == "wrote"
                else "failed",
            )

        # 1. Cause A pages once.
        self.assertEqual(publish_stall(cause_a), "raise")
        self.assertEqual([r["event"] for r in alarm_rows(self.jdir)], ["alarm_raised"])

        # 2. Ack cause A -> quiet pass removes card without emitting alarm_withdrawn.
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(alarms.main(["ack", aid, cause_a]), 0)
        self.assertEqual(publish_stall(cause_a), "quiet")
        self.assertEqual(json.loads(self.owner.read_text())["items"], [])
        self.assertEqual([r["event"] for r in alarm_rows(self.jdir)], ["alarm_raised"])

        # 3. Same continuous outage displays cause B while unhealed -> card updates on board, NO second alarm_raised.
        self.assertEqual(publish_stall(cause_b), "raise")
        self.assertEqual([i["id"] for i in json.loads(self.owner.read_text())["items"]], [aid])
        self.assertEqual([r["event"] for r in alarm_rows(self.jdir)], ["alarm_raised"])

        # 4. Heal via forget_and_save -> 1 heal; then recurrence with cause C -> 2nd raise!
        alarms.forget_and_save(aid, lambda: alarms.route_update(self.board, aid, "remove"))
        self.assertEqual(publish_stall(cause_c), "raise")
        rows = alarm_rows(self.jdir)
        self.assertEqual(
            [r["event"] for r in rows],
            ["alarm_raised", "alarm_withdrawn", "alarm_raised"],
        )
        self.assertTrue(rows[1]["data"].get("healed"))

        # 5. Direct heal via decide_and_publish (zero_merge pattern) clears paged so recurrence still pages.
        zm = "factory-zero-merge"
        zm_a = "No merge in 60 minutes with open PRs: repo/a"
        zm_b = "No merge in 60 minutes with open PRs: repo/b"
        self.assertEqual(
            alarms.decide_and_publish(
                zm, zm_a, lambda a: None if alarms.route_update(self.board, zm, "raise", self._item(zm, zm_a)) == "wrote" else "failed"
            ),
            "raise",
        )
        self.assertEqual(
            alarms.decide_and_publish(
                zm, zm_a, lambda a: None if alarms.route_update(self.board, zm, "remove", None) == "wrote" else "failed"
            ),
            "raise",
        )
        self.assertEqual(
            alarms.decide_and_publish(
                zm, zm_b, lambda a: None if alarms.route_update(self.board, zm, "raise", self._item(zm, zm_b)) == "wrote" else "failed"
            ),
            "raise",
        )
        zm_rows = [r for r in alarm_rows(self.jdir) if r["data"]["alarm"] == zm]
        self.assertEqual([r["event"] for r in zm_rows], ["alarm_raised", "alarm_withdrawn", "alarm_raised"])

    def test_watchdog_partial_recovery_and_recurrence_pages_again(self):
        """Round 3 Major: if two watchdog jobs fail, one recovers, then that job recurs while the other stays down, it pages again."""
        aid = "factory-watchdog"
        both = "gatekeep failing (last exit code 1); lanes failing (last exit code 2)"
        only_lanes = "lanes failing (last exit code 2)"

        def publish_wd(cause):
            return alarms.decide_and_publish(
                aid,
                cause,
                lambda a: None
                if alarms.board_update(
                    self.board,
                    aid,
                    "raise" if a in ("raise", "unchecked") else "remove",
                    self._item(aid, cause) if a in ("raise", "unchecked") else None,
                )
                == "wrote"
                else "failed",
            )

        # 1. Both jobs fail -> Raise #1.
        self.assertEqual(publish_wd(both), "raise")
        self.assertEqual([r["event"] for r in alarm_rows(self.jdir)], ["alarm_raised"])

        # 2. gatekeep recovers while lanes stays down -> no duplicate raise, active paged set narrows to lanes.
        self.assertEqual(publish_wd(only_lanes), "raise")
        self.assertEqual([r["event"] for r in alarm_rows(self.jdir)], ["alarm_raised"])

        # 3. gatekeep fails AGAIN while lanes is still down -> MUST emit Raise #2 for recurring gatekeep failure!
        self.assertEqual(publish_wd(both), "raise")
        self.assertEqual([r["event"] for r in alarm_rows(self.jdir)], ["alarm_raised", "alarm_raised"])

        # 4. Holding on both does not re-page; full heal emits 1 heal.
        self.assertEqual(publish_wd(both), "raise")
        alarms.forget_and_save(aid, lambda: alarms.board_update(self.board, aid, "remove"))
        rows = alarm_rows(self.jdir)
        self.assertEqual([r["event"] for r in rows], ["alarm_raised", "alarm_raised", "alarm_withdrawn"])
        self.assertTrue(rows[-1]["data"].get("healed"))

    def test_reconcile_raise_hold_heal_come_back(self):
        """Pass-level reconcile withdraws healed alarms on first clear pass."""
        aid = "lane-gate-rounds-shyamsivakumar-strategy-replay-workbench-1867"
        managed = {aid}
        self.assertEqual(
            alarms.reconcile(self.board, {aid: self._item(aid, "head aaa")}, managed=managed),
            "wrote",
        )
        self.assertEqual(
            alarms.reconcile(self.board, {aid: self._item(aid, "head bbb")}, managed=managed),
            "wrote",
        )
        self.assertEqual(
            alarms.reconcile(self.board, {aid: self._item(aid, "head ccc")}, managed=managed),
            "wrote",
        )
        self.assertEqual(alarms.reconcile(self.board, {}, managed=managed), "wrote")
        self.assertEqual(json.loads(self.board.read_text())["items"], [])
        self.assertEqual(
            alarms.reconcile(self.board, {aid: self._item(aid, "head ddd")}, managed=managed),
            "wrote",
        )

        rows = alarm_rows(self.jdir)
        self.assertEqual(
            [r["event"] for r in rows],
            ["alarm_raised", "alarm_withdrawn", "alarm_raised"],
        )
        self.assertTrue(rows[1]["data"].get("healed"))

    def test_owner_route_migration_preserves_single_raise_and_checks_unreadable_decisions(self):
        """Migrating an already-journaled decisions card to owner keeps 1 raise, 0 false heals; corrupt decisions fails clear_stale."""
        aid = "factory-overnight-stall"
        # Raise onto decisions.json first (journaled raise #1).
        self.assertEqual(
            alarms.board_update(self.board, aid, "raise", self._item(aid, "stalled: repo#1")),
            "wrote",
        )
        # Route update migrates it to owner board without a duplicate raise or false heal.
        self.assertEqual(
            alarms.route_update(self.board, aid, "raise", self._item(aid, "stalled: repo#1, repo#2")),
            "wrote",
        )
        self.assertEqual(json.loads(self.board.read_text())["items"], [])
        self.assertEqual([i["id"] for i in json.loads(self.owner.read_text())["items"]], [aid])
        # Second pass on owner board with different stalled list does not re-raise.
        self.assertEqual(
            alarms.route_update(self.board, aid, "raise", self._item(aid, "stalled: repo#3")),
            "wrote",
        )
        # Heal removes from owner board once.
        self.assertEqual(alarms.route_update(self.board, aid, "remove"), "wrote")
        self.assertEqual(json.loads(self.owner.read_text())["items"], [])

        rows = alarm_rows(self.jdir)
        self.assertEqual([r["event"] for r in rows], ["alarm_raised", "alarm_withdrawn"])
        self.assertTrue(rows[1]["data"].get("healed"))

        # Unreadable decisions.json during clear_stale must return failed and log (never silently 'wrote').
        self.board.write_text("{corrupt")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(alarms.route_update(self.board, aid, "remove"), "failed")
        self.assertIn("board unreadable", stderr.getvalue())

    def test_unreadable_board_keeps_behavior_and_logs(self):
        """Failure behavior: unreadable board keeps existing failure return, touches nothing, logs."""
        self.board.write_text("{corrupt json")
        # factory-watchdog routes to the owner board (#1788); point it at the same unreadable file so the case holds.
        owner = mock.patch.dict(os.environ, {"COORDINATOR_OWNER_BOARD": str(self.board)})
        owner.start(); self.addCleanup(owner.stop)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            res_update = alarms.board_update(
                self.board, "factory-watchdog", "raise", self._item("factory-watchdog", "exit 1")
            )
            res_reconcile = alarms.reconcile(
                self.board,
                {"factory-watchdog": self._item("factory-watchdog", "exit 1")},
                managed=lambda _: True,
            )
        self.assertEqual(res_update, "failed")
        self.assertEqual(res_reconcile, "failed")
        self.assertEqual(self.board.read_text(), "{corrupt json")
        self.assertIn("board unreadable", stderr.getvalue())
        self.assertEqual(alarm_rows(self.jdir), [])

        dir_board = self.root / "dir-board.json"
        dir_board.mkdir()
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(
                alarms.board_update(dir_board, "factory-watchdog", "remove"),
                "failed",
            )
        self.assertIn("board unreadable", stderr.getvalue())

    def test_mid_wait_state_change_cas_no_duplicate_raise(self):
        """Mid-wait state change: concurrent CAS writer raises alarm first -> retry does not double-raise."""
        aid = "factory-watchdog"
        real_read = alarms.read_board
        injected = {"done": False}

        def racy_read(path):
            before, board = real_read(path)
            if not injected["done"] and Path(path) == self.board and board is not None:
                injected["done"] = True
                concurrent = {
                    "items": [
                        {"id": "other-card", "group": "Coordinator", "cause": "other"},
                        self._item(aid, "gatekeep silent 200 min (limit 120)"),
                    ]
                }
                self.board.write_text(json.dumps(concurrent))
            return before, board

        with patch.object(alarms, "take_lock", return_value=None), \
                patch.object(alarms, "read_board", side_effect=racy_read):
            result = alarms.board_update(
                self.board, aid, "raise", self._item(aid, "gatekeep silent 215 min (limit 120)")
            )
        self.assertEqual(result, "wrote")
        ids = [i["id"] for i in json.loads(self.board.read_text())["items"]]
        self.assertIn("other-card", ids)
        self.assertIn(aid, ids)
        self.assertEqual(alarm_rows(self.jdir), [])

    def test_bad_input_and_partial_failure_and_multi_value_reconcile(self):
        """Bad input fails safe without removing cards; multi-value reconcile handles multiple boards and partial failures."""
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(alarms.reconcile(self.board, "not-a-dict"), "failed")
        self.assertIn("invalid reconcile input", stderr.getvalue())

        # Multi-value pass across decisions.json and mac-ops-owner.json.
        a_dec = "recut-SRW-10"
        a_own = "herdr-build-MO-10"

        def managed(aid):
            return aid in (a_dec, a_own)

        self.assertEqual(
            alarms.reconcile(
                self.board,
                {a_dec: self._item(a_dec, "cause 1"), a_own: self._item(a_own, "cause 1")},
                managed=managed,
            ),
            "wrote",
        )
        # Malformed active item fails BEFORE removing any existing card.
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(alarms.reconcile(self.board, {a_dec: "bad-item"}, managed=managed), "failed")
            self.assertEqual(alarms.reconcile(self.board, {}, managed="not-a-set"), "failed")
        self.assertIn("invalid active alarm item", stderr.getvalue())
        self.assertIn("invalid reconcile input", stderr.getvalue())
        self.assertEqual([i["id"] for i in json.loads(self.board.read_text())["items"]], [a_dec])
        self.assertEqual([i["id"] for i in json.loads(self.owner.read_text())["items"]], [a_own])

        # Hold a_own with updated cause; heal a_dec.
        self.assertEqual(
            alarms.reconcile(
                self.board,
                {a_own: self._item(a_own, "cause 2")},
                managed=managed,
            ),
            "wrote",
        )
        self.assertEqual(json.loads(self.board.read_text())["items"], [])
        self.assertEqual([i["id"] for i in json.loads(self.owner.read_text())["items"]], [a_own])
        rows = alarm_rows(self.jdir)
        self.assertEqual(
            [(r["event"], r["data"]["alarm"]) for r in rows],
            [
                ("alarm_raised", a_dec),
                ("alarm_raised", a_own),
                ("alarm_withdrawn", a_dec),
            ],
        )

        # Partial failure: corrupt owner board while decisions board is healthy.
        self.owner.write_text("{corrupt")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status = alarms.reconcile(
                self.board,
                {a_dec: self._item(a_dec, "cause 3"), a_own: self._item(a_own, "cause 3")},
                managed={a_dec, a_own},
            )
        self.assertEqual(status, "failed")
        self.assertEqual([i["id"] for i in json.loads(self.board.read_text())["items"]], [a_dec])
        self.assertEqual(self.owner.read_text(), "{corrupt")
        self.assertIn("board unreadable", stderr.getvalue())

    def test_replay_stream_has_zero_repeated_raises_while_open(self):
        """Replaying repeated raises of open incidents through board_update yields 0 repeats."""
        stream = [
            ("alarm_raised", "factory-watchdog", "Coordinator", "gatekeep silent 200 min (limit 120)"),
            ("alarm_raised", "factory-watchdog", "Coordinator", "gatekeep silent 250 min (limit 120)"),
            ("alarm_raised", "factory-overnight-stall", "Coordinator", "stalled: a#1"),
            ("alarm_raised", "factory-overnight-stall", "Coordinator", "stalled: a#1, b#2"),
            ("alarm_withdrawn", "factory-watchdog", "Coordinator", None),
            ("alarm_raised", "factory-watchdog", "Coordinator", "gatekeep silent 200 min (limit 120)"),
        ]
        for kind, aid, group, cause in stream:
            if kind == "alarm_raised":
                alarms.board_update(self.board, aid, "raise", self._item(aid, cause, group=group))
            else:
                alarms.board_update(self.board, aid, "remove")

        emitted = [(r["event"], r["data"]["alarm"]) for r in alarm_rows(self.jdir)]
        self.assertEqual(
            emitted,
            [
                ("alarm_raised", "factory-watchdog"),
                ("alarm_raised", "factory-overnight-stall"),
                ("alarm_withdrawn", "factory-watchdog"),
                ("alarm_raised", "factory-watchdog"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
