import contextlib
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
        """Raise, hold across cause updates, heal, come back: 2 raises and 1 heal."""
        aid = "factory-watchdog"
        self.assertEqual(
            alarms.board_update(self.board, aid, "raise", self._item(aid, "gatekeep exit 1")),
            "wrote",
        )
        # Hold for several passes, including when cause/title text drifts while open.
        self.assertEqual(
            alarms.board_update(self.board, aid, "raise", self._item(aid, "gatekeep exit 1")),
            "wrote",
        )
        self.assertEqual(
            alarms.board_update(
                self.board, aid, "raise", self._item(aid, "gatekeep exit 1; lanes exit 2")
            ),
            "wrote",
        )
        self.assertEqual(
            alarms.board_update(
                self.board, aid, "raise", self._item(aid, "gatekeep exit 78; lanes exit 2")
            ),
            "wrote",
        )
        # Board card stays present with updated cause, but journal has only 1 raise.
        items = json.loads(self.board.read_text())["items"]
        self.assertEqual([i["id"] for i in items], [aid])
        self.assertEqual(items[0]["cause"], "gatekeep exit 78; lanes exit 2")

        # First healthy pass heals and removes from board.
        self.assertEqual(alarms.board_update(self.board, aid, "remove"), "wrote")
        self.assertEqual(json.loads(self.board.read_text())["items"], [])
        # Subsequent healthy pass emits no duplicate heal.
        self.assertEqual(alarms.board_update(self.board, aid, "remove"), "wrote")

        # Incident comes back -> raises a second time.
        self.assertEqual(
            alarms.board_update(self.board, aid, "raise", self._item(aid, "gatekeep exit 1")),
            "wrote",
        )

        rows = alarm_rows(self.jdir)
        events = [r["event"] for r in rows]
        self.assertEqual(events, ["alarm_raised", "alarm_withdrawn", "alarm_raised"])
        healed = rows[1]["data"]
        self.assertTrue(healed.get("healed"), f"heal event missing healed=True: {healed}")
        self.assertEqual(healed.get("reason"), "healed")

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
        # Heal: condition no longer holds on pass 4.
        self.assertEqual(alarms.reconcile(self.board, {}, managed=managed), "wrote")
        self.assertEqual(json.loads(self.board.read_text())["items"], [])
        # Come back on pass 5.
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

    def test_owner_route_migration_does_not_emit_false_heal(self):
        """Migrating a stale owner alarm off decisions.json must not journal a heal."""
        aid = "factory-overnight-stall"
        self.board.write_text(json.dumps({"items": [self._item(aid, "stalled: repo#1")]}))
        self.assertEqual(
            alarms.route_update(self.board, aid, "raise", self._item(aid, "stalled: repo#1, repo#2")),
            "wrote",
        )
        # Stale copy removed from decisions.json; active copy on owner board.
        self.assertEqual(json.loads(self.board.read_text())["items"], [])
        self.assertEqual([i["id"] for i in json.loads(self.owner.read_text())["items"]], [aid])
        # Second pass with different stalled list does not re-raise.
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

    def test_acked_mute_removal_is_not_journaled_as_healed(self):
        """A quiet tick removes the card with reason='acked' (healed=False), while heal sets healed=True."""
        aid = "factory-watchdog"
        cause = "gatekeep failing (last exit code 1)"
        self.assertEqual(
            alarms.decide_and_publish(
                aid,
                cause,
                lambda a: None
                if alarms.board_update(self.board, aid, "raise", self._item(aid, cause)) == "wrote"
                else "failed",
            ),
            "raise",
        )
        self.assertEqual(alarms.main(["ack", aid, cause]), 0)
        self.assertEqual(
            alarms.decide_and_publish(
                aid,
                cause,
                lambda a: None
                if alarms.board_update(self.board, aid, "remove" if a == "quiet" else "raise") == "wrote"
                else "failed",
            ),
            "quiet",
        )
        rows = alarm_rows(self.jdir)
        self.assertEqual([r["event"] for r in rows], ["alarm_raised", "alarm_withdrawn"])
        self.assertFalse(rows[1]["data"].get("healed"))
        self.assertEqual(rows[1]["data"].get("reason"), "acked")

    def test_unreadable_board_keeps_behavior_and_logs(self):
        """Failure behavior: unreadable board keeps existing failure return, touches nothing, logs."""
        self.board.write_text("{corrupt json")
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

        # Directory in place of board file (OSError, not FileNotFoundError) also fails cleanly.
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
                # Simulate another publisher writing both an unrelated item and this alarm mid-wait.
                concurrent = {
                    "items": [
                        {"id": "other-card", "group": "Coordinator", "cause": "other"},
                        self._item(aid, "gatekeep exit 1"),
                    ]
                }
                self.board.write_text(json.dumps(concurrent))
            return before, board

        with patch.object(alarms, "take_lock", return_value=None), \
                patch.object(alarms, "read_board", side_effect=racy_read):
            result = alarms.board_update(
                self.board, aid, "raise", self._item(aid, "gatekeep exit 2")
            )
        self.assertEqual(result, "wrote")
        ids = [i["id"] for i in json.loads(self.board.read_text())["items"]]
        self.assertIn("other-card", ids)
        self.assertIn(aid, ids)
        # Because the alarm was already present after the concurrent write, retry emits no duplicate raise.
        self.assertEqual(alarm_rows(self.jdir), [])

    def test_bad_input_and_partial_failure_and_multi_value_reconcile(self):
        """Bad input fails safe; multi-value reconcile handles multiple boards and partial failures."""
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(alarms.reconcile(self.board, "not-a-dict"), "failed")
        self.assertIn("invalid active", stderr.getvalue())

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

        # Bad item value and bad managed type fail safe without crashing.
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(alarms.reconcile(self.board, {a_dec: "bad-item"}), "failed")
            self.assertEqual(alarms.reconcile(self.board, {}, managed="not-a-set"), "failed")
        self.assertIn("invalid active alarm item", stderr.getvalue())
        self.assertIn("invalid managed alarm set", stderr.getvalue())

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
        """Replaying repeated raises of an open incident through alarm_event yields 0 repeats."""
        stream = [
            ("alarm_raised", "factory-watchdog", "Coordinator", "gatekeep exit 1"),
            ("alarm_raised", "factory-watchdog", "Coordinator", "gatekeep exit 1; lanes exit 2"),
            ("alarm_raised", "factory-watchdog", "Coordinator", "gatekeep exit 78"),
            ("alarm_raised", "factory-overnight-stall", "Coordinator", "stalled: a#1"),
            ("alarm_raised", "factory-overnight-stall", "Coordinator", "stalled: a#1, b#2"),
            ("alarm_withdrawn", "factory-watchdog", "Coordinator", None),
            ("alarm_raised", "factory-watchdog", "Coordinator", "gatekeep exit 1"),
        ]
        board = {"items": []}
        emitted = []
        for kind, aid, group, cause in stream:
            if kind == "alarm_raised":
                item = self._item(aid, cause, group=group)
                event = alarms.alarm_event(board, aid, "raise", item)
                board, _ = alarms.change_board(board, aid, "raise", item)
            else:
                event = alarms.alarm_event(board, aid, "remove", None)
                board, _ = alarms.change_board(board, aid, "remove", None)
            if event is not None:
                emitted.append((event[0], aid))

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
