import importlib.machinery, importlib.util, io, json, os, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib import error as url_error, request as url_request
from coordinator.bin import incident_filer
ROOT = Path(__file__).resolve().parents[1]; FIXTURE, TICKET_PATH, CFG_PATH = ROOT / "evidence/MO-1914/incidents-payload.json", ROOT / "coordinator/bin/ticket", ROOT / "coordinator/config/tickets.json"
class IncidentFilerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root, self.state, self.payload = Path(self.tmp.name), Path(self.tmp.name) / "state.json", json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.env = patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.root / "journal"), "COORD_INCIDENT_FILER": "on"}); self.env.start(); self.addCleanup(self.env.stop)
    def _runner(self, *, fail_open_id=None, open_code=1, fail_start=False):
        calls, nxt = [], [800]
        def run(cmd, timeout=120):
            calls.append(cmd)
            if "open" in cmd:
                if fail_open_id and fail_open_id in cmd[cmd.index("--title") + 1]: return SimpleNamespace(returncode=open_code, stdout="", stderr="gh err")
                nxt[0] += 1; return SimpleNamespace(returncode=0, stdout=json.dumps({"url": f"https://github.com/shyamsivakumar/alpha-agent/issues/{nxt[0]}"}), stderr="")
            return SimpleNamespace(returncode=1 if fail_start else 0, stdout="" if fail_start else "queued #1", stderr="start failed" if fail_start else "")
        return calls, run
    def test_recorded_payload_dedupes_opens_valid_tickets_and_starts_neon(self):
        loader = importlib.machinery.SourceFileLoader("ticket_mod", str(TICKET_PATH)); mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader)); loader.exec_module(mod)
        cfg, (calls, run), seen_tok, expected = json.loads(CFG_PATH.read_text(encoding="utf-8")), self._runner(), [], [self.payload["incidents"][0], self.payload["incidents"][2]]
        opener = lambda req, timeout=10: (seen_tok.append(req.get_header("X-internal-token")), io.BytesIO(FIXTURE.read_bytes()))[1]
        self.assertEqual([r["id"] for r in incident_filer.poll(self.payload, state_file=self.state)], [r["id"] for r in expected])
        filed = incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", token="tok-secret-99", state_file=self.state, now=100.0, opener=opener, runner=run); opens = [c for c in calls if "open" in c]
        self.assertEqual((len(filed), seen_tok, all(r["started"] for r in filed), len(opens), len([c for c in calls if "start" in c])), (2, ["tok-secret-99"], True, 2, 2))
        for idx, inc in enumerate(expected):
            body, labels = opens[idx][opens[idx].index("--body") + 1], opens[idx][opens[idx].index("--label") + 1]
            self.assertTrue("builder:neon" in labels and f"node bot1/incidents/verify.cjs --incident {inc['id']}" in body and f"<!-- incident-id: {inc['id']} -->" in body and mod.check_body(cfg, mod.fill_standing_instruction(cfg, body), labels.split(","), repo=incident_filer.TARGET_REPO) is None)
        self.assertEqual((incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=self.state, now=200.0, opener=opener, runner=run), incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=self.state, now=500.0, opener=opener, runner=run), len(calls), len(seen_tok)), ([], [], 4, 2))
        with patch.dict(os.environ, {"COORD_INCIDENT_FILER": "off"}): self.assertEqual((incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=self.state, now=900.0, opener=opener, runner=run), len(seen_tok)), ([], 2))
    def test_security_reconciliation_and_failure_paths(self):
        _, run = self._runner(); sentinel = "SECRET_TOKEN_XYZ_987"
        self.assertEqual((incident_filer.incident_pass(url="http://127.0.0.1:9/internal/incidents", token=sentinel, state_file=self.state, now=1000.0, opener=lambda r, timeout=10: (_ for _ in ()).throw(url_error.URLError(f"refused {sentinel}")), runner=run), incident_filer.incident_pass(url="http://example.com/internal/incidents", token=sentinel, state_file=self.state, now=1005.0, runner=run), incident_filer.incident_pass(url="file:///etc/passwd", state_file=self.state, now=1005.0, runner=run)), ([], [], []))
        with self.assertRaises(url_error.HTTPError): incident_filer._NoRedirect().redirect_request(url_request.Request("https://a.test/x"), None, 302, "Found", {}, "https://evil.test/y")
        race = lambda req, timeout=10: (self.state.write_text(json.dumps({"last_poll": 0.0, "seen": {self.payload["incidents"][0]["id"]: {"issue": 799, "started": True}}})), io.BytesIO(FIXTURE.read_bytes()))[1]
        s2, (c2, r2), (_, ok_run) = self.root / "partial.json", self._runner(fail_open_id="1578436280394448942", open_code=1, fail_start=True), self._runner()
        res, reconciled = incident_filer.incident_pass(url="http://127.0.0.1:9/internal/incidents", state_file=s2, now=1000.0, opener=lambda r, timeout=10: io.BytesIO(FIXTURE.read_bytes()), runner=r2), incident_filer.incident_pass(url="http://127.0.0.1:9/internal/incidents", state_file=s2, now=1400.0, opener=lambda r, timeout=10: io.BytesIO(FIXTURE.read_bytes()), runner=ok_run)
        self.assertEqual(([r["id"] for r in incident_filer.incident_pass(url="http://127.0.0.1:9/internal/incidents", state_file=self.state, now=1010.0, opener=race, runner=run)], len(res), res[0]["started"], len(reconciled), reconciled[0]["started"], reconciled[0]["issue"], json.loads(s2.read_text())["seen"][self.payload["incidents"][0]["id"]]["pending"], len([c for c in c2 if "open" in c])), ([self.payload["incidents"][2]["id"]], 1, False, 1, True, 801, True, 2))
        bad_state = self.root / "corrupt.json"; bad_state.write_text("{not-json"); self.assertNotIn("rm -rf", incident_filer.issue_body({**self.payload["incidents"][0], "bundle": {**self.payload["incidents"][0]["bundle"], "replayCommand": "rm -rf / && echo pwn"}}))
        self.assertEqual((incident_filer.file({**self.payload["incidents"][0], "id": "ghp_secret1234567890"}, state_file=s2, runner=ok_run), incident_filer.file({**self.payload["incidents"][0], "id": "oversize:1", "bundle": {**self.payload["incidents"][0]["bundle"], "actual": "x" * 7000}}, state_file=s2, runner=ok_run), incident_filer.poll(self.payload, state_file=bad_state), incident_filer.file(self.payload["incidents"][0], state_file=bad_state, runner=ok_run)), (None, None, [], None))
        rows_json = json.dumps(list(incident_filer.journal.recent_rows())); self.assertTrue(sentinel not in rows_json and "ghp_secret" not in rows_json)
