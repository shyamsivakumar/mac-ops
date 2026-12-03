import unittest

from tests.test_gatekeep_backstop_reviewer import load_coordq


REPO = "o/r"
HEAD = "ab" * 20
HELD = {"event": "merge_held", "repo": REPO, "pr": 5, "head": HEAD, "data": {"reason": "prompt hold"}}
THREAD = "gate-thread"
HOLD = ("o/r#5", "prompt hold")


class RequestIdGrammarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.coordq = load_coordq()

    def test_parser_and_hold_lookup_share_gate_grammar(self):
        ids = self.coordq.request_id
        gate = ids.gate(REPO, 5, HEAD)
        ticket = ids.ticket(REPO, 5, 2)
        self.assertEqual(gate, f"gate:o/r#5:{HEAD}")
        self.assertEqual(ticket, "ticket:o/r#5:a2")
        parsed = ids.Id("gate", REPO, 5, HEAD)
        for key, identity, hold in (
            (gate, parsed, HOLD),
            (gate + ":retry1", parsed._replace(suffix="retry1"), HOLD),
            (f"GATE:O/R#005:{HEAD.upper()}", parsed._replace(repo="O/R"), HOLD),
            (gate + ":Base:main:Retry1", parsed._replace(suffix="Base:main:Retry1"), HOLD),
            (gate + ":", parsed._replace(suffix=""), HOLD),
            (f"gate:o r#5:{HEAD}", ids.Id("other"), None),
            (f"gate:o/r#5#6:{HEAD}", ids.Id("other"), None),
            (ticket, ids.Id("build", REPO, ticket=5, attempt=2), None),
        ):
            with self.subTest(key=key):
                self.assertEqual(ids.parse(key), identity)
                self.assertEqual(self.coordq.held_gate_thread(THREAD, {key: THREAD}, [HELD]), hold)

    def test_rejects_malformed_gate_receipts(self):
        for key, repo in (
            (None, REPO),
            (f"gate:o:r#5:{HEAD}", "o:r"),
            (f"gate:{REPO}#5:{HEAD}\n", REPO),
            (f"gate:{REPO}#5:{HEAD[:9]}", REPO),
        ):
            with self.subTest(key=key):
                row = {**HELD, "repo": repo}
                self.assertIsNone(self.coordq.held_gate_thread(THREAD, {key: THREAD}, [row]))

    def test_hold_is_pinned_to_the_current_head_and_thread(self):
        stale = f"gate:{REPO}#5:{'c' * 40}"
        current = f"gate:{REPO}#5:{HEAD}"
        receipts = {stale: THREAD, 9: THREAD, current: "other-thread"}
        self.assertIsNone(self.coordq.held_gate_thread(THREAD, receipts, [HELD]))
        receipts[current + ":retry2"] = THREAD
        self.assertEqual(self.coordq.held_gate_thread(THREAD, receipts, [None, HELD]), HOLD)

    def test_parse_keeps_other_journal_id_kinds(self):
        ids = self.coordq.request_id
        self.assertEqual(ids.parse(f"fix:{REPO}#5:{HEAD}:retry1"),
                         ids.Id("fix", REPO, 5, HEAD, suffix="retry1"))
        self.assertEqual(ids.parse(f"continue:{REPO}#5:{HEAD}"), ids.Id("continue", REPO, 5, HEAD))
        self.assertEqual(ids.parse(f"work:{REPO}#5:a12"), ids.Id("build", REPO, ticket=5, attempt=12))
        self.assertEqual(ids.parse(f"gate:{REPO}#5:a2"), ids.Id("other"))
        self.assertEqual(ids.parse(9), ids.Id("other"))
