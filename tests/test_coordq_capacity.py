import argparse
import io
import itertools
import json
import os
import tempfile
import unittest
from collections import Counter
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq


def const(value):
    return lambda *_: value


def gate_key(n):
    return f"gate:o/r#{n}:{'a' * 40}"


def ticket_key(n):
    return f"ticket:o/r#{n}:a1"


def launch(n, key=None, priority=0, title="burst", **extra):
    args = {"clientRequestId": key} if key else {}
    return {
        "id": n,
        "tool": "t3_thread_launch",
        "args": args,
        "priority": priority,
        "title": title,
        **extra,
    }


def sends(count):
    return [
        {
            "id": n,
            "tool": "t3_thread_send",
            "args": {"threadId": str(n)},
            "priority": 0,
            "title": "burst",
        }
        for n in range(1, count + 1)
    ]


def unique_launch_reply():
    counter = itertools.count(1)
    return lambda tool, args, rules=None: (
        0,
        json.dumps({"threadId": f"mcp:launch:{next(counter)}"}),
    )


LAUNCH_7 = launch(7, title="launch")


class CapacityTests(unittest.TestCase):
    def fresh(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.q = load_coordq()
        self.q.DIR = self.tmp.name
        self.q.live = const(2)
        self.q.cap = const(6)
        self.q.active_thread_ids = lambda: set()
        self.q.review_max = const(3)
        self.q.save(
            {
                "next": 2,
                "items": [
                    {
                        "id": 1,
                        "tool": "t3_thread_launch",
                        "args": {},
                        "priority": 0,
                        "title": "queued",
                    }
                ],
            }
        )

    def refill(self):
        candidates = self.q.Candidates(
            [
                {"repository": {"nameWithOwner": "o/r"}, "number": n, "title": str(n)}
                for n in range(10)
            ],
            [],
            (),
            {},
            {"o/r": 10},
        )
        with (
            patch.object(self.q, "board_candidates", return_value=candidates),
            patch.object(self.q, "ticket_start", return_value=(0, "started")) as start,
        ):
            self.q.refill(argparse.Namespace(dry_run=False))
            return start.call_count

    def refill_starts(self, candidates, live):
        self.q.save({"next": 1, "items": []})
        self.q.live = const(live)
        with (
            patch.object(self.q, "board_candidates", return_value=candidates),
            patch.object(self.q, "ticket_start", return_value=(0, "started")) as start,
            patch.object(self.q, "last_refill", return_value=None),
        ):
            self.q.refill(argparse.Namespace(dry_run=False))
        return [call.args[:2] for call in start.call_args_list]

    def queue_burst(self, key=ticket_key):
        self.q.save({"next": 31, "items": [launch(n, key(n)) for n in range(1, 31)]})
        self.q.live = const(0)

    def run_drain(self, live_builds=0, reviews=()):
        threads = {f"b{n}" for n in range(live_builds)} | {
            f"r{n}" for n in range(len(reviews))
        }
        Path(self.tmp.name, "dispatch-receipts.json").write_text(
            json.dumps({gate_key(n): f"r{n}" for n in range(len(reviews))})
        )
        self.q.live = lambda: len(threads)
        started = []

        def start(tool, args, rules=None):
            started.append(args["clientRequestId"])
            self.assertLessEqual(len(threads) + len(self.q.load()["reserved"]), 6)
            return 0, json.dumps({"threadId": f"new{len(started)}"})

        with (
            patch.object(self.q, "active_thread_ids", return_value=threads),
            patch.object(self.q, "thread_status", return_value="running"),
            patch.object(self.q, "call", side_effect=start),
        ):
            self.q.drain()
        return started

    def recording_lock(self, held):
        class Recording(self.q.Lock):
            def __enter__(self):
                held.append("enter")
                return super().__enter__()

            def __exit__(self, *exc):
                held.append("exit")
                return super().__exit__(*exc)

        return Recording

    def dispatch_log(self):
        return Path(self.tmp.name, "dispatch.log").read_text()

    def test_slot_accounting_and_refill(self):
        refill_cases = (
            ("nonempty_queue_fills_only_two_slots_with_lagging_count", 2, 0, (), 2),
            ("six_used_starts_nothing", 5, 0, (), 0),
            (
                "refill_starts_builds_when_review_backlog_queued",
                0,
                10,
                ((("review",), 10), (("build",), 0), ((), 3)),
                3,
            ),
        )
        for name, live, review_backlog, used, starts in refill_cases:
            with self.subTest(case=name):
                self.fresh()
                if review_backlog:
                    self.queue_burst(gate_key)
                    data = self.q.load()
                    data["items"] = data["items"][:review_backlog]
                    self.q.save(data)
                self.q.live = const(live)
                for args, count in used:
                    self.assertEqual(self.q.used_slots(*args), count)
                self.assertEqual(self.refill(), starts)

        no_ceiling = object()
        lane_cases = (
            ("lanes_max_floor_reached", 9, 24, "abc", no_ceiling, 3, 0, None),
            ("lanes_max_fills_idle_slots", 9, 24, "abc", 5, 3, 2, None),
            ("lanes_max_never_exceeds_cap", 6, 10, "abcd", 8, 4, 1, None),
            *(
                (
                    f"invalid_ceiling_{bad!r}_falls_back_to_floor",
                    6,
                    10,
                    "abc",
                    bad,
                    3,
                    0,
                    3,
                )
                for bad in (True, "5", 1, -2)
            ),
        )
        for (
            name,
            cap,
            todo_count,
            active,
            ceiling,
            live,
            starts,
            effective,
        ) in lane_cases:
            with self.subTest(case=name):
                self.fresh()
                self.q.cap = const(cap)
                todo = [
                    {
                        "repository": {"nameWithOwner": "o/s"},
                        "number": n,
                        "title": str(n),
                    }
                    for n in range(todo_count)
                ]
                ceilings = () if ceiling is no_ceiling else ({"o/s": ceiling},)
                candidates = self.q.Candidates(
                    todo, [], (), {"o/s": set(active)}, {"o/s": 3}, *ceilings
                )
                if effective is not None:
                    self.assertEqual(candidates.ceilings["o/s"], effective)
                self.assertEqual(len(self.refill_starts(candidates, live)), starts)

        with self.subTest(case="no_repo_starves"):
            self.fresh()
            label = [{"name": "stage:todo"}]
            rows = [
                {
                    "repository": {"nameWithOwner": repo},
                    "number": n,
                    "title": str(n),
                    "labels": label,
                }
                for repo, count in (("o/s", 24), ("o/a", 1))
                for n in range(1, count + 1)
            ]
            candidates = self.q.lane_candidates(
                rows, set(), {}, (), {}, {"o/s": 3, "o/a": 1}, {"o/s": 5}
            )
            self.assertEqual(
                sorted({repo for repo, _ in self.refill_starts(candidates, 3)}),
                ["o/a", "o/s"],
            )

        with self.subTest(case="used_slots_counts_unseen_launch_reservations"):
            self.fresh()
            self.q.live = const(0)
            self.q.save(
                {
                    "next": 2,
                    "items": [],
                    "reserved": {"1": self.q.time.time(), "2": self.q.time.time()},
                    "reservedThreads": {"1": "launch:b1", "2": "send-only"},
                    "reservedClass": {"1": "build", "2": "build"},
                }
            )
            self.assertEqual(self.q.used_slots("build"), 1)
            self.assertEqual(self.q.used_slots(), 1)
            with patch.object(self.q, "active_thread_ids", return_value={"b1"}):
                self.assertEqual(self.q.used_slots("build"), 1)

        with self.subTest(case="unreadable_receipts_stop_drain_and_refill"):
            self.fresh()
            Path(self.tmp.name, "dispatch-receipts.json").write_text("{corrupt")
            self.assertIsNone(self.q.used_slots())
            self.assertIsNone(self.q.used_slots("build"))
            self.assertEqual(self.refill(), 0)
            self.q.live = const(0)
            with (
                patch.object(self.q, "active_thread_ids", return_value=set()),
                patch.object(self.q, "call", return_value=(0, "{}")) as start,
            ):
                self.q.drain()
            start.assert_not_called()
            Path(self.tmp.name, "dispatch-receipts.json").write_text(
                json.dumps({"gate:o/r#1:aaa": None})
            )
            self.assertIsNone(self.q.used_slots())
            self.assertIsNone(self.q.used_slots("build"))

    def test_drain_starts_and_reservations(self):
        launched = (0, json.dumps({"threadId": "mcp:launch:one"}))
        reserved_7 = "launch:mcp:launch:one"
        cases = (
            {
                "name": "expired_reservation_does_not_block",
                "next": 31,
                "items": [launch(n, ticket_key(n)) for n in range(1, 31)],
                "reserved": {"old": (601, None)},
                "status": "running",
                "call": (0, json.dumps({"threadId": "t"})),
                "checks": [("calls", None, 5), ("not_in", ("reserved",), "old")],
            },
            {
                "name": "sends_hold_no_slot",
                "next": 31,
                "items": sends(30),
                "live": 6,
                "active": {str(n) for n in range(6)},
                "call": (0, "{}"),
                "checks": [("calls", None, 30)],
            },
            {
                "name": "launch_burst_does_not_overshoot_the_cap_with_a_lagging_count",
                "next": 40,
                "items": [launch(n) for n in range(1, 31)],
                "status": "running",
                "call": unique_launch_reply(),
                "checks": [("calls", None, 5)],
            },
            {
                "name": "failed_start_releases_reservation",
                "next": 31,
                "items": sends(1),
                "call": (1, "failed"),
                "checks": [("eq", ("reserved",), {})],
            },
            {
                "name": "a_timeout_three_minutes_old_releases_a_slot_nobody_uses",
                "next": 31,
                "items": sends(1),
                "reserved": {"stale": (181, "mcp:launch:gone")},
                "status": "running",
                "call": (0, "{}"),
                "checks": [("not_in", ("reserved",), "stale")],
            },
            {
                "name": "pre_steps_reserve_their_own_slots",
                "next": 31,
                "items": [
                    {
                        **sends(1)[0],
                        "pre": [
                            {"tool": "t3_thread_send", "args": {"threadId": "pre"}}
                        ],
                    }
                ],
                "call": [(0, "{}"), (1, "failed"), (1, "failed"), (1, "failed")],
                "checks": [
                    ("len", ("reserved",), 1),
                    ("values", ("reservedThreads",), {"pre"}),
                ],
            },
            {
                "name": "successful_launch_holds_its_slot_until_the_thread_is_visible",
                "next": 2,
                "items": [LAUNCH_7],
                "status": "running",
                "call": launched,
                "checks": [
                    ("in", ("reserved",), "7"),
                    ("eq", ("reservedThreads", "7"), reserved_7),
                    ("eq", ("items",), []),
                ],
            },
            {
                "name": "terminal_thread_releases_a_launch_slot_that_was_never_seen_live",
                "next": 2,
                "items": [],
                "reserved": {"7": (0, reserved_7)},
                "status": "completed",
                "checks": [
                    ("eq", ("reserved",), {}),
                    ("eq", ("reservedThreads",), {}),
                    (
                        "log",
                        None,
                        "released reservation #7: thread mcp:launch:one is completed",
                    ),
                ],
            },
            {
                "name": "unfinished_thread_keeps_a_launch_slot_inside_the_three_minute_timeout",
                "next": 2,
                "items": [],
                "reserved": {"7": (120, reserved_7)},
                "status": "waiting",
                "checks": [("in", ("reserved",), "7")],
            },
            {
                "name": "launch_without_thread_id_keeps_its_reservation",
                "next": 2,
                "items": [LAUNCH_7],
                "call": (0, "{}"),
                "checks": [
                    ("in", ("reserved",), "7"),
                    ("log", None, "reservation #7 retained"),
                ],
            },
        )
        for case in cases:
            with self.subTest(case=case["name"]):
                self.fresh()
                queue = {"next": case["next"], "items": case["items"]}
                if "reserved" in case:
                    now = self.q.time.time()
                    queue["reserved"] = {
                        key: now - age for key, (age, _) in case["reserved"].items()
                    }
                    threads = {
                        key: thread
                        for key, (_, thread) in case["reserved"].items()
                        if thread
                    }
                    if threads:
                        queue["reservedThreads"] = threads
                self.q.save(queue)
                self.q.live = const(case.get("live", 0))
                with ExitStack() as stack:
                    stack.enter_context(
                        patch.object(
                            self.q,
                            "active_thread_ids",
                            return_value=case.get("active", set()),
                        )
                    )
                    if "status" in case:
                        stack.enter_context(
                            patch.object(
                                self.q, "thread_status", return_value=case["status"]
                            )
                        )
                    call = None
                    if "call" in case:
                        reply = case["call"]
                        kwargs = (
                            {"return_value": reply}
                            if isinstance(reply, tuple)
                            else {"side_effect": reply}
                        )
                        call = stack.enter_context(
                            patch.object(self.q, "call", **kwargs)
                        )
                    self.q.drain()
                saved = self.q.load()
                for op, path, want in case["checks"]:
                    if op == "calls":
                        self.assertEqual(call.call_count, want)
                        continue
                    if op == "log":
                        self.assertIn(want, self.dispatch_log())
                        continue
                    got = saved
                    for key in path:
                        got = got[key]
                    if op == "eq":
                        self.assertEqual(got, want)
                    elif op == "in":
                        self.assertIn(want, got)
                    elif op == "not_in":
                        self.assertNotIn(want, got)
                    elif op == "len":
                        self.assertEqual(len(got), want)
                    elif op == "values":
                        self.assertEqual(set(got.values()), want)
                    else:
                        self.fail(f"unknown check {op}")

        with self.subTest(case="burst_with_stale_total_and_individual_visibility"):
            self.fresh()
            self.queue_burst()
            visible = set()
            started = []

            def start(tool, args, rules=None):
                started.append(f"t{len(started) + 1}")
                self.assertLessEqual(len(visible) + len(self.q.load()["reserved"]), 5)
                return 0, json.dumps({"threadId": started[-1]})

            with (
                patch.object(
                    self.q, "active_thread_ids", side_effect=lambda: set(visible)
                ),
                patch.object(self.q, "thread_status", return_value="running"),
                patch.object(self.q, "call", side_effect=start),
            ):
                self.q.drain()
                self.assertEqual(len(started), 5)
                for thread in started[:]:
                    visible.add(thread)
                    self.q.drain()
                    self.assertEqual(len(started), 5)
                    self.assertEqual(len(visible) + len(self.q.load()["reserved"]), 5)

        with self.subTest(case="exhausted_item_removed_reported_and_logged_once"):
            self.fresh()
            data = self.q.load()
            data["items"][0].update(
                attempts=self.q.MAX_ATTEMPTS, last_error="missing projectId"
            )
            self.q.save(data)
            self.q.drain()
            self.q.drain()
            self.assertEqual(self.q.load()["items"], [])
            out = io.StringIO()
            with (
                patch.object(self.q, "load_counts", return_value={}),
                redirect_stdout(out),
            ):
                self.q.cmd_status(None)
            self.assertEqual(json.loads(out.getvalue())["failed"][0]["id"], 1)
            self.assertEqual(
                self.dispatch_log().count(
                    "DROPPED #1 after 3 attempts: missing projectId"
                ),
                1,
            )

    def test_drain_mixes_reviews_and_builds(self):
        cases = (
            (
                "reviews_do_not_starve_builds",
                31,
                [
                    launch(
                        n,
                        gate_key(n) if n <= 10 else ticket_key(n),
                        5000 if n <= 10 else 0,
                    )
                    for n in range(1, 16)
                ],
                0,
                (),
                Counter({"gate": 3, "ticket": 3}),
            ),
            (
                "builds_do_not_starve_reviews",
                31,
                [
                    launch(
                        n,
                        gate_key(1) if n == 1 else ticket_key(1),
                        0 if n == 1 else 100,
                    )
                    for n in range(1, 4)
                ],
                5,
                (),
                [gate_key(1)],
            ),
            (
                "no_head_of_line_block",
                3,
                [
                    launch(
                        1,
                        ticket_key(1),
                        9,
                        "two",
                        pre=[
                            {
                                "tool": "t3_thread_launch",
                                "args": {"clientRequestId": ticket_key(9)},
                            }
                        ],
                    ),
                    launch(2, ticket_key(2), 0, "one"),
                ],
                4,
                (1,),
                [ticket_key(2)],
            ),
        )
        for name, next_id, items, live_builds, reviews, expected in cases:
            with self.subTest(case=name):
                self.fresh()
                self.q.save({"next": next_id, "items": items})
                started = self.run_drain(live_builds=live_builds, reviews=reviews)
                if isinstance(expected, Counter):
                    self.assertEqual(
                        Counter(key.split(":")[0] for key in started), expected
                    )
                else:
                    self.assertEqual(started, expected)

    def run_status_recorded(self):
        self.q.save(
            {
                "next": 2,
                "items": [],
                "reserved": {"7": self.q.time.time()},
                "reservedThreads": {"7": "launch:mcp:launch:one"},
            }
        )
        real_save, held, saves, reads, lookups = self.q.save, [], [], [], []

        def save(queue):
            saves.append(list(held))
            return real_save(queue)

        def live_ids():
            reads.append(list(held))
            return set()

        def status(thread):
            lookups.append(list(held))
            return "completed"

        with (
            patch.object(self.q, "Lock", self.recording_lock(held)),
            patch.object(self.q, "save", side_effect=save),
            patch.object(self.q, "active_thread_ids", side_effect=live_ids),
            patch.object(self.q, "thread_status", side_effect=status),
            patch.object(self.q, "load_counts", return_value={}),
            redirect_stdout(io.StringIO()) as out,
        ):
            self.q.cmd_status(None)
        return {
            "saves": saves,
            "reads": reads,
            "lookups": lookups,
            "reported": json.loads(out.getvalue())["reserved"],
            "stored": self.q.load()["reserved"],
        }

    def test_reconciliation_and_writer_lock_order(self):
        reconcile_cases = (
            (
                "a_reservation_taken_after_the_thread_read_is_left_alone",
                "new",
                "mcp:launch:t",
                {"mcp:launch:t"},
                False,
                True,
                False,
            ),
            (
                "a_reservation_the_snapshot_holds_is_still_released",
                "7",
                "mcp:launch:t",
                {"mcp:launch:t"},
                True,
                False,
                False,
            ),
            (
                "a_snapshot_reconciliation_never_looks_a_status_up",
                "7",
                "launch:mcp:launch:one",
                set(),
                True,
                True,
                True,
            ),
        )
        for name, key, thread, active, snapshotted, kept, no_lookup in reconcile_cases:
            with self.subTest(case=name):
                self.fresh()
                now = self.q.time.time()
                queue = {
                    "next": 2,
                    "items": [],
                    "reserved": {key: now},
                    "reservedThreads": {key: thread},
                }
                snapshot = {key: {"at": now, "thread": thread}} if snapshotted else {}
                with ExitStack() as stack:
                    status = (
                        stack.enter_context(patch.object(self.q, "thread_status"))
                        if no_lookup
                        else None
                    )
                    save = stack.enter_context(patch.object(self.q, "save"))
                    self.q.reconcile_reservations(queue, active, {}, snapshot=snapshot)
                if no_lookup:
                    status.assert_not_called()
                    save.assert_not_called()
                if kept:
                    self.assertIn(key, queue["reserved"])
                else:
                    self.assertEqual(queue["reserved"], {})

        status_cases = (
            (
                "status_reconciles_under_the_writer_lock_the_start_takes",
                {"saves": [["enter"]], "reads": [[]], "reported": {}},
            ),
            (
                "status_reads_launch_statuses_before_taking_the_writer_lock",
                {"lookups": [[]], "reported": {}, "stored": {}},
            ),
            (
                "status_reconciles_a_reservation_its_launch_no_longer_needs",
                {"reported": {}, "stored": {}},
            ),
        )
        for name, expected in status_cases:
            with self.subTest(case=name):
                self.fresh()
                recorded = self.run_status_recorded()
                self.assertEqual(
                    {field: recorded[field] for field in expected}, expected
                )

        with self.subTest(
            case="a_start_reads_the_thread_list_before_taking_the_writer_lock"
        ):
            self.fresh()
            self.q.save(
                {
                    "next": 2,
                    "items": [],
                    "started": [
                        {
                            "id": 1,
                            "title": "older",
                            "target": "other",
                            "thread": "other",
                            "actionKey": "",
                            "at": self.q.time.time(),
                        }
                    ],
                }
            )
            held, reads = [], []

            def live_ids():
                reads.append(list(held))
                return {"other"}

            args = argparse.Namespace(
                args=json.dumps({"threadId": "mcp:launch:builder", "message": "fix"}),
                title="MO#544 gate findings",
                priority=800,
                tool="t3_thread_send",
                action_key=None,
            )
            with (
                patch.object(self.q, "Lock", self.recording_lock(held)),
                patch.object(self.q, "active_thread_ids", side_effect=live_ids),
                patch.object(self.q, "drain"),
                redirect_stderr(io.StringIO()),
                redirect_stdout(io.StringIO()),
            ):
                try:
                    self.q.cmd_start(args)
                except SystemExit as e:
                    self.assertEqual(e.code, 0)
            self.assertEqual(reads[0], [])
            self.assertIn("enter", held)


class QueueCrashSafetyTests(unittest.TestCase):
    def fresh(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.q = load_coordq()
        self.q.DIR = self.tmp.name
        env = patch.dict(os.environ, {"COORD_JOURNAL_DIR": self.tmp.name + "/j"})
        env.start()
        self.addCleanup(env.stop)
        self.q.DECISIONS_PATH = self.tmp.name + "/decisions.json"
        Path(self.q.DECISIONS_PATH).write_text(json.dumps({"items": []}))

    def stopped(self):
        return Path(self.tmp.name, "dispatch.stopped").exists()

    def test_queue_crash_safety(self):
        corrupt, prev = '{"next":1,"items":[', '{"next":5,"items":[]}'
        load_cases = (
            (
                "a_corrupt_queue_with_no_prev_stops_dispatch_and_returns_empty",
                None,
                1,
                {
                    "load": {"next": 1, "items": []},
                    "stopped": True,
                    "journal": "queue.json invalid and no queue.json.prev",
                },
            ),
            (
                "a_fallback_raises_one_board_item_once",
                prev,
                2,
                {"board_why": "rm dispatch.stopped"},
            ),
            (
                "a_truncated_queue_falls_back_and_stops_dispatch",
                prev,
                1,
                {"next": 5, "stopped": True},
            ),
        )
        for name, previous, loads, want in load_cases:
            with self.subTest(case=name):
                self.fresh()
                Path(self.tmp.name, "queue.json").write_text(corrupt)
                if previous:
                    Path(self.tmp.name, "queue.json.prev").write_text(previous)
                loaded = [self.q.load() for _ in range(loads)]
                if "load" in want:
                    self.assertEqual(loaded[0], want["load"])
                if "next" in want:
                    self.assertEqual(loaded[0]["next"], want["next"])
                if "stopped" in want:
                    self.assertEqual(self.stopped(), want["stopped"])
                if "journal" in want:
                    journal = "".join(
                        p.read_text() for p in Path(self.tmp.name, "j").iterdir()
                    )
                    self.assertIn(want["journal"], journal)
                if "board_why" in want:
                    board = json.loads(Path(self.q.DECISIONS_PATH).read_text())
                    items = [
                        e
                        for e in board["items"]
                        if isinstance(e, dict)
                        and e.get("id") == "factory-dispatch-stopped"
                    ]
                    self.assertEqual(len(items), 1)
                    self.assertIn(want["board_why"], items[0]["why"])

        with self.subTest(case="dispatch_and_refill_refuse_while_stopped"):
            self.fresh()
            Path(self.tmp.name, "dispatch.stopped").write_text("")
            with (
                patch.object(self.q, "drain") as drain,
                patch.object(self.q, "board_candidates") as candidates,
            ):
                self.q.cmd_dispatch(argparse.Namespace(dry_run=False))
                self.q.refill(argparse.Namespace(dry_run=False))
            drain.assert_not_called()
            candidates.assert_not_called()

        with self.subTest(case="save_keeps_the_previous_queue"):
            self.fresh()
            self.q.save({"next": 1, "items": []})
            self.q.save({"next": 2, "items": []})
            saved_prev = json.loads(Path(self.tmp.name, "queue.json.prev").read_text())
            self.assertEqual(saved_prev["next"], 1)

        with self.subTest(case="first_dispatch_after_corruption_dispatches_nothing"):
            self.fresh()
            self.q.live = const(0)
            self.q.cap = const(6)
            Path(self.tmp.name, "queue.json").write_text('{"next":2,"items":[')
            Path(self.tmp.name, "queue.json.prev").write_text(
                json.dumps(
                    {
                        "next": 2,
                        "items": [
                            {
                                "id": 1,
                                "tool": "t3_thread_send",
                                "args": {"threadId": "1"},
                                "priority": 0,
                                "title": "pending",
                            }
                        ],
                    }
                )
            )
            with (
                patch.object(self.q, "call", return_value=(0, "{}")) as call,
                patch.object(self.q, "active_thread_ids", return_value=set()),
                patch.object(self.q, "flush_provider_blocks"),
                patch.object(self.q, "safe_refill"),
            ):
                self.q.cmd_dispatch(argparse.Namespace(dry_run=False))
            call.assert_not_called()
            self.assertTrue(self.stopped())

def load_tests(loader, standard_tests, pattern):
    from tests import (
        case_api_floor_priority,
        case_capacity_15_agents,
        case_coord_tick_budget_proof,
        case_coord_tick_fallback_proof,
        case_coordq_action_key,
        case_coordq_dynamic_load_proof,
        case_coordq_explicit_model_proof,
        case_coordq_message_dedupe,
        case_coordq_rate_limit,
        case_coordq_runner_launch,
        case_coordq_runner_reads,
        case_coordq_start_not_blocked_proof,
        case_coordq_t3_board,
        case_dispatch_pass_bounded,
        case_gh_read_helper_coordq_proof,
        case_insufficient_balance_block,
        case_morph_daily_limit_learned,
        case_morph_minute_only,
        case_neon_uncapped,
        case_quota_record_proof,
        case_refusal_spike_detector,
        case_start_lock_replay,
        case_tick_dead_page_proof,
        case_tick_health,
    )
    from tests._support import domain_load_tests

    return domain_load_tests(
        __name__,
        "CoordqDomainTests",
        [
            case_api_floor_priority,
            case_capacity_15_agents,
            case_coord_tick_budget_proof,
            case_coord_tick_fallback_proof,
            case_coordq_action_key,
            case_coordq_dynamic_load_proof,
            case_coordq_explicit_model_proof,
            case_coordq_message_dedupe,
            case_coordq_rate_limit,
            case_coordq_runner_launch,
            case_coordq_runner_reads,
            case_coordq_start_not_blocked_proof,
            case_coordq_t3_board,
            case_dispatch_pass_bounded,
            case_gh_read_helper_coordq_proof,
            case_insufficient_balance_block,
            case_morph_daily_limit_learned,
            case_morph_minute_only,
            case_neon_uncapped,
            case_quota_record_proof,
            case_refusal_spike_detector,
            case_start_lock_replay,
            case_tick_dead_page_proof,
            case_tick_health,
        ],
        groups=12,
    )(loader, standard_tests, pattern)
