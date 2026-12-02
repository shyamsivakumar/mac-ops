import contextlib
import io
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
import route

loader = SourceFileLoader("coordq_router_shadow_proof", str(ROOT / "coordinator/bin/coordq"))
coordq = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(coordq)


class RouterShadowDefaultProof(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.config = self.home / "tickets.json"
        self.shadow = self.home / ".local/state/coordinator/router-shadow.jsonl"
        environment = patch.dict(os.environ, {
            "COORDQ_TICKETS_CONFIG": str(self.config), "COORDQ_DIR": str(self.home),
            "COORD_JOURNAL_DIR": str(self.shadow.parent),
            "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json"),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.candidates = [entry for entry in route.models.in_order("build", task_type="standard")
                           if entry["id"] in {"cursor", "terra", "sonnet"}]
        self.results = [
            {"event": "route_result", "kind": "standard", "model": model, "data": {
                "provider": provider, "verified": True, "cost_usd": cost, "seconds": 10,
            }}
            for provider, model, cost in (("cursor", "default", 1), ("codex", "gpt-6.1-terra", 2),
                                          ("claudeAgent", "claude-sonnet-5-5", 4))
        ]

    def record(self, chosen="default", *, rows=None, blocked=(), now=100, ticket="example/repo#1"):
        return route.shadow_default("standard", chosen, iter(self.results if rows is None else rows),
                                    ticket=ticket, candidates=self.candidates, blocked=blocked, now=now)

    def read_rows(self):
        return [json.loads(line) for line in self.shadow.read_text().splitlines()]

    def launch(self, ticket, selection, active_counts=None):
        args = {"taskType": "standard", "clientRequestId": f"ticket:example/repo#{ticket}:a1"}
        if selection is not None:
            args["modelSelection"] = selection
        with patch.object(coordq.orb_bridge, "on", return_value=False), \
                patch.object(coordq.model_list, "blocked_identities", return_value=set()), \
                patch.object(coordq, "TICKETS_CONFIG", str(self.config)), \
                patch.object(coordq, "LAST_ACTIVE_COUNTS", active_counts), \
                patch.object(route.models, "in_order", return_value=self.candidates), \
                patch.object(route, "signals", return_value=self.results), \
                patch.object(coordq, "t3_call", return_value=(0, "{}")) as send:
            self.assertEqual(coordq.call("t3_thread_launch", args), (0, "{}"))
        send.assert_called_once()
        return send.call_args.args[1]["modelSelection"]

    def test_explicit_and_automatic_launch_each_write_one_row(self):
        default = {"instanceId": "cursor", "model": "default"}
        self.assertEqual(self.launch(1, default, {"codex:gpt-6.1-terra": 1}), default)
        self.assertEqual(self.launch(2, None), default)
        rows = self.read_rows()
        self.assertEqual([row["ticket"] for row in rows], ["example/repo#1", "example/repo#2"])
        self.assertEqual([row["would_pick"] for row in rows], ["gpt-6.1-terra", "gpt-6.1-terra"])
        self.assertEqual([row["why"]["active_on_route"] for row in rows], [1, 0])

    def test_transport_preserves_default_when_shadow_write_fails(self):
        default = {"instanceId": "cursor", "model": "default"}
        self.shadow.mkdir(parents=True)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(self.launch(1, default), default)
        self.assertEqual(stderr.getvalue().splitlines(),
                         ["router-shadow: could not record launch (IsADirectoryError)"])

    def test_transport_skips_nondefault_and_disabled_shadow(self):
        terra = {"instanceId": "codex", "model": "gpt-6.1-terra"}
        default = {"instanceId": "cursor", "model": "default"}
        self.assertEqual(self.launch(1, terra), terra)
        self.config.write_text('{"routerShadow":"off"}')
        self.assertEqual(self.launch(2, default), default)
        self.assertFalse(self.shadow.exists())

    def test_one_row_uses_learned_rank_and_returns_default(self):
        self.assertEqual(route.choose("standard", self.candidates, self.results, now=100)["id"], "cursor")
        self.assertFalse(self.shadow.exists())
        self.assertEqual(self.record(), "default")
        row, = self.read_rows()
        self.assertEqual(set(row), {"ts", "ticket", "task_type", "chosen", "would_pick", "why"})
        self.assertEqual((row["ts"], row["ticket"], row["task_type"], row["chosen"], row["would_pick"]),
                         (100, "example/repo#1", "standard", "default", "gpt-6.1-terra"))
        self.assertEqual(row["why"]["provider"], "codex")
        self.assertEqual(row["why"]["verified"], 1)
        self.assertEqual(row["why"]["cost_usd"], 2)

    def test_switch_changes_between_launches_and_nondefault_skips(self):
        self.config.write_text('{"routerShadow":"off"}')
        self.assertEqual(self.record(), "default")
        self.config.write_text('{"routerShadow":"on"}')
        self.assertEqual(self.record("gpt-6.1-terra"), "gpt-6.1-terra")
        self.assertFalse(self.shadow.exists())
        self.record()
        self.config.write_text('{"routerShadow":"off"}')
        self.record()
        self.assertEqual(len(self.read_rows()), 1)

    def test_reset_during_wait_and_multiple_tickets(self):
        rows = [*self.results, {"kind": "reset", "provider": "codex", "at": 100}]
        self.record(rows=rows, now=99, ticket="example/repo#2")
        self.record(rows=rows, now=100, ticket="example/repo#3")
        self.assertEqual([(row["ticket"], row["would_pick"]) for row in self.read_rows()],
                         [("example/repo#2", "claude-sonnet-5-5"), ("example/repo#3", "gpt-6.1-terra")])

    def test_empty_alternative_and_malformed_history(self):
        blocked = ("codex:gpt-6.1-terra", "claudeAgent:claude-sonnet-5-5")
        self.assertEqual(self.record(rows=[None, {"event": "route_result", "data": 1}], blocked=blocked),
                         "default")
        row, = self.read_rows()
        self.assertIsNone(row["would_pick"])
        self.assertEqual(row["why"], {"outcome": "no eligible non-default model"})

    def test_malformed_config_preserves_selection(self):
        self.config.write_text('{"routerShadow":')
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(self.record(), "default")
        self.assertFalse(self.shadow.exists())
        self.assertEqual(len(stderr.getvalue().splitlines()), 1)
        self.assertIn("router-shadow", stderr.getvalue())

    def test_unwritable_target_preserves_selection_and_logs_once(self):
        self.shadow.mkdir(parents=True)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(self.record(), "default")
        self.assertTrue(self.shadow.is_dir())
        self.assertEqual(len(stderr.getvalue().splitlines()), 1)
        self.assertIn("router-shadow", stderr.getvalue())

    def test_short_write_keeps_previous_rows_and_next_append_valid(self):
        self.record(ticket="example/repo#1")
        write = os.write
        stderr = io.StringIO()
        with patch.object(route.os, "write", side_effect=lambda fd, line: write(fd, line[:20])), \
                contextlib.redirect_stderr(stderr):
            self.assertEqual(self.record(ticket="example/repo#2"), "default")
        self.record(ticket="example/repo#3")
        self.assertEqual([row["ticket"] for row in self.read_rows()], ["example/repo#1", "example/repo#3"])
        self.assertEqual(len(stderr.getvalue().splitlines()), 1)

    def test_block_snapshot_does_not_rewrite_provider_state(self):
        block_file = self.home / route.models.BLOCKED_FILE
        old = '{"blocked":{"codex:gpt-6.1-terra":{"expires_at":200},"cursor:default":{"expires_at":99}}}'
        block_file.write_text(old)
        self.record(blocked=None)
        row, = self.read_rows()
        self.assertEqual(row["would_pick"], "claude-sonnet-5-5")
        self.assertEqual(block_file.read_text(), old)
