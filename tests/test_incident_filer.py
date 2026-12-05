import importlib.machinery, importlib.util, io, json, os, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib import error as url_error
from coordinator.bin import incident_filer
ROOT = Path(__file__).resolve().parents[1]
FIXTURE, TICKET_PATH, CFG_PATH = ROOT / "evidence/MO-1914/incidents-payload.json", ROOT / "coordinator/bin/ticket", ROOT / "coordinator/config/tickets.json"
class IncidentFilerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root, self.state, self.payload = Path(self.tmp.name), Path(self.tmp.name) / "state.json", json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.env = patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.root / "journal"), "COORD_INCIDENT_FILER": "on"}); self.env.start(); self.addCleanup(self.env.stop)
    def _runner(self, *, fail_open_id=None, fail_start=False):
        calls, nxt = [], [800]
        def run(cmd, timeout=120):
            calls.append(cmd)
            if "open" in cmd:
                if fail_open_id and fail_open_id in cmd[cmd.index("--title") + 1]: return SimpleNamespace(returncode=1, stdout="", stderr="gh 502")
                nxt[0] += 1; return SimpleNamespace(returncode=0, stdout=json.dumps({"url": f"https://github.com/shyamsivakumar/alpha-agent/issues/{nxt[0]}"}), stderr="")
            return SimpleNamespace(returncode=1 if fail_start else 0, stdout="" if fail_start else "queued #1", stderr="start failed" if fail_start else "")
        return calls, run
    def test_recorded_payload_dedupes_opens_valid_tickets_and_starts_neon(self):
        loader = importlib.machinery.SourceFileLoader("ticket_mod", str(TICKET_PATH)); mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader)); loader.exec_module(mod)
        cfg, (calls, run), seen_tok, expected = json.loads(CFG_PATH.read_text(encoding="utf-8")), self._runner(), [], [self.payload["incidents"][0], self.payload["incidents"][2]]
        self.assertEqual([r["id"] for r in incident_filer.poll(self.payload, state_file=self.state)], [r["id"] for r in expected])
        opener = lambda req, timeout=10: (seen_tok.append(req.get_header("X-internal-token")), io.BytesIO(FIXTURE.read_bytes()))[1]
        filed = incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", token="tok-secret-99", state_file=self.state, now=100.0, opener=opener, runner=run); opens = [c for c in calls if "open" in c]
        self.assertEqual((len(filed), seen_tok, all(r["started"] for r in filed), len(opens), len([c for c in calls if "start" in c])), (2, ["tok-secret-99"], True, 2, 2))
        for idx, inc in enumerate(expected):
            body, labels = opens[idx][opens[idx].index("--body") + 1], opens[idx][opens[idx].index("--label") + 1]
            self.assertTrue("builder:neon" in labels and inc["bundle"]["replayCommand"] in body and mod.check_body(cfg, mod.fill_standing_instruction(cfg, body), labels.split(","), repo=incident_filer.TARGET_REPO) is None)
        self.assertEqual((incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=self.state, now=200.0, opener=opener, runner=run), incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=self.state, now=500.0, opener=opener, runner=run), len(calls), len(seen_tok)), ([], [], 4, 2))
        with patch.dict(os.environ, {"COORD_INCIDENT_FILER": "off"}): self.assertEqual((incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=self.state, now=900.0, opener=opener, runner=run), len(seen_tok)), ([], 2))
    def test_unreachable_mid_wait_partial_and_bad_input_failure_paths(self):
        _, run = self._runner(); sentinel = "SECRET_TOKEN_XYZ_987"
        self.assertEqual(incident_filer.incident_pass(url="http://127.0.0.1:9/internal/incidents", token=sentinel, state_file=self.state, now=1000.0, opener=lambda r, timeout=10: (_ for _ in ()).throw(url_error.URLError(f"refused {sentinel}")), runner=run), [])
        rows = list(incident_filer.journal.recent_rows()); self.assertTrue(any(r["event"] == "incident_poll_failed" for r in rows) and sentinel not in json.dumps(rows))
        race = lambda req, timeout=10: (self.state.write_text(json.dumps({"last_poll": 0.0, "seen": {self.payload["incidents"][0]["id"]: {"issue": 799}}})), io.BytesIO(FIXTURE.read_bytes()))[1]
        self.assertEqual([r["id"] for r in incident_filer.incident_pass(url="http://127.0.0.1:9/internal/incidents", state_file=self.state, now=1010.0, opener=race, runner=run)], [self.payload["incidents"][2]["id"]])
        s2, (c2, r2) = self.root / "partial.json", self._runner(fail_open_id="1578436280394448942", fail_start=True)
        res = incident_filer.incident_pass(url="http://127.0.0.1:9/internal/incidents", state_file=s2, now=1000.0, opener=lambda r, timeout=10: io.BytesIO(FIXTURE.read_bytes()), runner=r2)
        bad_state = self.root / "corrupt.json"; bad_state.write_text("{not-json")
        self.assertEqual((len(res), res[0]["started"], incident_filer.file(self.payload["incidents"][2], state_file=s2, runner=r2, now=1005.0), len([c for c in c2 if "open" in c]), incident_filer.file({"id": "bad\nid", "kind": "k", "bundle": {}}, state_file=s2, runner=r2), incident_filer.incident_pass(url="file:///etc/passwd", state_file=s2, now=2000.0, runner=r2), incident_filer.poll(self.payload, state_file=bad_state), incident_filer.file(self.payload["incidents"][0], state_file=bad_state, runner=r2)), (1, False, None, 2, None, [], [], None))
