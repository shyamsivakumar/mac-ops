import importlib.machinery, importlib.util, io, json, os, subprocess, sys, tempfile, unittest
from http import client as http_client
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib import error as url_error, request as url_request
from coordinator.bin import incident_filer, tick_health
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
    def test_prelaunch_spawn_failure_clears_pending_while_postlaunch_stays_protected(self):
        row = self.payload["incidents"][0]
        for exc in (BlockingIOError("spawn unavailable"), FileNotFoundError("python missing")):
            st = self.root / f"spawn-{type(exc).__name__}.json"
            self.assertIsNone(incident_filer.file(row, state_file=st, runner=Mock(side_effect=exc), now=1000.0))
            self.assertEqual(incident_filer.poll([row], state_file=st), [row])
            calls, ok_run = self._runner()
            res = incident_filer.file(row, state_file=st, runner=ok_run, now=1005.0)
            self.assertEqual((res["issue"], res["started"], len([c for c in calls if "open" in c])), (801, True, 1))
        st_popen_fail = self.root / "popen-fail.json"
        with patch.object(incident_filer.subprocess, "Popen", side_effect=BlockingIOError("eagain")):
            self.assertIsNone(incident_filer.file(row, state_file=st_popen_fail, now=1000.0))
        self.assertEqual(incident_filer.poll([row], state_file=st_popen_fail), [row])
        st_comm_fail, fake_proc = self.root / "comm-fail.json", Mock()
        fake_proc.communicate.side_effect = OSError("pipe read failed")
        with patch.object(incident_filer.subprocess, "Popen", return_value=fake_proc):
            self.assertIsNone(incident_filer.file(row, state_file=st_comm_fail, now=1000.0))
        self.assertEqual(incident_filer.poll([row], state_file=st_comm_fail), [])
        st_refused = self.root / "refused.json"
        _, refused_run = self._runner(fail_open_id="1578436280394448942", open_code=2)
        self.assertIsNone(incident_filer.file(row, state_file=st_refused, runner=refused_run, now=1000.0))
        self.assertEqual(incident_filer.poll([row], state_file=st_refused), [row])
        for name, runner in (
            ("timeout", Mock(side_effect=subprocess.TimeoutExpired(["ticket"], 120))),
            ("child", Mock(side_effect=ChildProcessError("reaped"))),
            ("badjson", lambda cmd, timeout=120: SimpleNamespace(returncode=0, stdout="{bad", stderr="")),
            ("foreignurl", lambda cmd, timeout=120: SimpleNamespace(returncode=0, stdout=json.dumps({"url": "https://evil.example/shyamsivakumar/alpha-agent/issues/801"}), stderr="")),
        ):
            st = self.root / f"uncertain-{name}.json"
            self.assertIsNone(incident_filer.file(row, state_file=st, runner=runner, now=1000.0))
            self.assertEqual(incident_filer.poll([row], state_file=st), [])
            calls, ok_run = self._runner()
            self.assertIsNone(incident_filer.file(row, state_file=st, runner=ok_run, now=1005.0))
            self.assertEqual(calls, [])
    def test_reconcile_pending_against_incident_marker_and_mid_wait_race(self):
        row, iid = self.payload["incidents"][0], self.payload["incidents"][0]["id"]
        marker, single = f"<!-- incident-id: {iid} -->", json.dumps({"incidents": [row]}).encode()
        st_found = self.root / "reconcile-found.json"
        self.assertIsNone(incident_filer.file(row, state_file=st_found, runner=Mock(side_effect=subprocess.TimeoutExpired(["ticket"], 120)), now=1000.0))
        calls, base_run = self._runner()
        def found_run(cmd, timeout=120):
            if cmd[0] == "gh":
                calls.append(cmd)
                return SimpleNamespace(returncode=0, stdout=json.dumps([
                    {"number": 700, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/700", "body": f"<!-- incident-id: other -->\nquoted:\n{marker}", "createdAt": "2026-12-04T15:20:00Z"},
                    {"number": 812, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/812", "body": f"{marker}\nbody", "createdAt": "2026-12-04T15:30:00Z"},
                ]), stderr="")
            return base_run(cmd, timeout=timeout)
        res = incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=st_found, now=1050.0, force=True, opener=lambda r, timeout=10: io.BytesIO(single), runner=found_run)
        self.assertEqual((res, len([c for c in calls if "open" in c]), len([c for c in calls if "start" in c])), ([{"id": iid, "issue": 812, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/812", "started": True}], 0, 1))
        st_gw = self.root / "reconcile-gw.json"
        self.assertIsNone(incident_filer.file(row, state_file=st_gw, runner=Mock(side_effect=subprocess.TimeoutExpired(["ticket"], 120)), now=1000.0))
        with patch.object(incident_filer.gh_gateway, "run", return_value=SimpleNamespace(returncode=0, stdout="[]", stderr="")) as mock_gw:
            incident_filer.reconcile_pending(state_file=st_gw, now=1400.0)
        self.assertEqual(mock_gw.call_args.args[0][:4], ["gh", "issue", "list", "-R"])
        self.assertEqual(incident_filer.poll([row], state_file=st_gw), [row])
        st_bad = self.root / "reconcile-bad.json"
        self.assertIsNone(incident_filer.file(row, state_file=st_bad, runner=Mock(side_effect=subprocess.TimeoutExpired(["ticket"], 120)), now=1000.0))
        for bad_rows in ([{}], [{"number": True, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/1", "body": marker, "createdAt": "2026-12-04T15:30:00Z"}], [{"number": 812, "url": "https://evil.example/shyamsivakumar/alpha-agent/issues/812", "body": marker, "createdAt": "2026-12-04T15:30:00Z"}], [{"number": 812, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/812", "body": marker, "createdAt": "2026-12-04T15:30:00Z"}, {"number": 813, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/813", "body": marker, "createdAt": "2026-12-04T15:31:00Z"}]):
            bad_gh = lambda cmd, timeout=120, payload=bad_rows: SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
            self.assertEqual(incident_filer.reconcile_pending(state_file=st_bad, runner=bad_gh, now=1400.0), [])
            self.assertTrue(json.loads(st_bad.read_text())["seen"][iid]["pending"])
        st_clear = self.root / "reconcile-clear.json"
        self.assertIsNone(incident_filer.file(row, state_file=st_clear, runner=Mock(side_effect=subprocess.TimeoutExpired(["ticket"], 120)), now=1000.0))
        empty_gh = lambda cmd, timeout=120: SimpleNamespace(returncode=0, stdout="[]", stderr="") if cmd[0] == "gh" else SimpleNamespace(returncode=1, stdout="", stderr="unexpected")
        self.assertEqual(incident_filer.reconcile_pending(state_file=st_clear, runner=empty_gh, now=1100.0), [])
        self.assertTrue(json.loads(st_clear.read_text())["seen"][iid]["pending"])
        trunc_rows = [{"number": n, "url": f"https://github.com/shyamsivakumar/alpha-agent/issues/{n}", "body": "other", "createdAt": "2026-12-05T00:00:00Z"} for n in range(1, 101)]
        trunc_gh = lambda cmd, timeout=120: SimpleNamespace(returncode=0, stdout=json.dumps(trunc_rows), stderr="") if cmd[0] == "gh" else SimpleNamespace(returncode=1, stdout="", stderr="unexpected")
        self.assertEqual(incident_filer.reconcile_pending(state_file=st_clear, runner=trunc_gh, now=1400.0), [])
        self.assertTrue(json.loads(st_clear.read_text())["seen"][iid]["pending"])
        c_clear, r_clear = self._runner()
        res_clear = incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=st_clear, now=1400.0, force=True, opener=lambda r, timeout=10: io.BytesIO(single), runner=lambda cmd, timeout=120: SimpleNamespace(returncode=0, stdout="[]", stderr="") if cmd[0] == "gh" else r_clear(cmd, timeout=timeout))
        self.assertEqual((len(res_clear), res_clear[0]["issue"], res_clear[0]["started"], len([c for c in c_clear if "open" in c])), (1, 801, True, 1))
        st_race = self.root / "reconcile-race.json"
        self.assertIsNone(incident_filer.file(row, state_file=st_race, runner=Mock(side_effect=subprocess.TimeoutExpired(["ticket"], 120)), now=1000.0))
        def race_gh(cmd, timeout=120):
            st_race.write_text(json.dumps({"last_poll": 1000.0, "seen": {iid: {"issue": 900, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/900", "started": True}}}))
            return SimpleNamespace(returncode=0, stdout="[]", stderr="")
        self.assertEqual(incident_filer.reconcile_pending(state_file=st_race, runner=race_gh, now=1400.0), [])
        self.assertEqual(json.loads(st_race.read_text())["seen"][iid]["issue"], 900)
    def test_tick_health_incident_pass_and_scheduled_alarm_wiring(self):
        calls, run = self._runner()
        opener = lambda req, timeout=10: io.BytesIO(FIXTURE.read_bytes())
        self.assertEqual(tick_health.incident_pass(scheduled=False, url="http://127.0.0.1:8787/internal/incidents", state_file=self.state, now=100.0, opener=opener, runner=run), [])
        self.assertEqual(calls, [])
        filed = tick_health.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=self.state, now=100.0, opener=opener, runner=run)
        self.assertEqual((len(filed), len([c for c in calls if "open" in c])), (2, 2))
        st_batch, (_, base_batch), now_box = self.root / "batch-ts.json", self._runner(), [1000.0]
        def slow_batch(cmd, timeout=120):
            res = base_batch(cmd, timeout=timeout)
            if "open" in cmd: now_box[0] += 400.0
            return res
        with patch.object(incident_filer.time, "time", side_effect=lambda: now_box[0]):
            incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=st_batch, opener=opener, runner=slow_batch)
        seen_batch = json.loads(st_batch.read_text())["seen"]
        self.assertEqual((seen_batch[self.payload["incidents"][0]["id"]]["filed_at"], seen_batch[self.payload["incidents"][2]["id"]]["filed_at"]), (1000.0, 1400.0))
        st_http = self.root / "http-err.json"
        self.assertEqual(tick_health.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=st_http, now=200.0, opener=Mock(side_effect=http_client.IncompleteRead(b"part")), runner=run), [])
        opaque = "opaque-read-secret-42"
        echoed = {**self.payload["incidents"][0], "bundle": {**self.payload["incidents"][0]["bundle"], "actual": f"leaked {opaque}"}}
        c_tok, r_tok = self._runner()
        self.assertEqual(incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", token=opaque, state_file=self.root / "tok.json", now=300.0, opener=lambda r, timeout=10: io.BytesIO(json.dumps({"incidents": [echoed]}).encode()), runner=r_tok), [])
        self.assertEqual(c_tok, [])
        with patch.dict(os.environ, {"PAPER_INTERNAL_READ_TOKEN": opaque}):
            with self.assertRaises(ValueError): incident_filer.issue_body(echoed)
        self.assertNotIn(opaque, json.dumps(list(incident_filer.journal.recent_rows())))
        with patch.object(tick_health, "stale_log_alarm", return_value=""), patch.object(tick_health, "job_exit_alarms", return_value=""), patch.object(tick_health, "drift_alarm", return_value=""), patch.object(tick_health, "stop_rules_alarm", return_value=""), patch.object(tick_health, "refusal_alarm", return_value=""), patch.object(tick_health.subprocess, "run", return_value=SimpleNamespace(stdout="")), patch.object(tick_health, "incident_pass", return_value=[]) as mock_pass:
            with patch.object(sys, "argv", ["/tmp/coordq"]): tick_health.tick_alarm()
            mock_pass.assert_not_called()
            with patch.object(sys, "argv", ["/tmp/coord-tick"]): tick_health.tick_alarm()
            mock_pass.assert_called_once_with(scheduled=True)
        with patch.object(tick_health.incident_filer, "incident_pass", side_effect=OSError("disk full")):
            self.assertEqual(tick_health.incident_pass(scheduled=True), [])
        with patch.object(tick_health.incident_filer, "incident_pass", side_effect=RuntimeError("boom")):
            self.assertEqual(tick_health.incident_pass(scheduled=True), [])
    def test_rejects_secret_or_token_in_published_kind_and_fields(self):
        base, clean = self.payload["incidents"][0], self.payload["incidents"][2]
        token = "opaque-read-token"
        for bad_kind in (token, f"err_{token}_1"):
            row = {**base, "kind": bad_kind}
            with self.assertRaises(ValueError): incident_filer.issue_body(row, token=token)
            with patch.dict(os.environ, {"PAPER_INTERNAL_READ_TOKEN": token}):
                with self.assertRaises(ValueError): incident_filer.issue_body(row)
            calls, run = self._runner()
            st = self.root / f"kind-{bad_kind}.json"
            self.assertEqual(incident_filer.poll([row], state_file=st, token=token), [])
            self.assertIsNone(incident_filer.file(row, state_file=st, runner=run, token=token))
            self.assertEqual(calls, [])
        for pat_kind in ("ghp_secret1234567890", "sk-12345678"):
            row = {**base, "kind": pat_kind}
            with self.assertRaises(ValueError): incident_filer.issue_body(row)
            calls, run = self._runner()
            self.assertEqual(incident_filer.poll([row], state_file=self.root / f"pat-{pat_kind}.json"), [])
            self.assertIsNone(incident_filer.file(row, state_file=self.root / f"pat-{pat_kind}.json", runner=run))
            self.assertEqual(calls, [])
        tok_q = 'tok"quote\\slash'
        row_q = {**base, "bundle": {**base["bundle"], "posts": [{"text": f"leaked {tok_q}"}]}}
        with self.assertRaises(ValueError): incident_filer.issue_body(row_q, token=tok_q)
        c_mix, r_mix = self._runner()
        st_mix = self.root / "kind-mixed.json"
        mixed = json.dumps({"incidents": [{**base, "kind": token}, clean]}).encode()
        filed = incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", token=token, state_file=st_mix, now=500.0, opener=lambda r, timeout=10: io.BytesIO(mixed), runner=r_mix)
        self.assertEqual(([r["id"] for r in filed], len([c for c in c_mix if "open" in c]), list(json.loads(st_mix.read_text())["seen"])), ([clean["id"]], 1, [clean["id"]]))
        self.assertNotIn(token, json.dumps(list(incident_filer.journal.recent_rows())))
    def test_rejects_numeric_count_encoded_echoes_and_persisted_secret_recovery(self):
        base = self.payload["incidents"][0]
        num_tok = "42424242"
        row_cnt = {**base, "count": int(num_tok)}
        with self.assertRaises(ValueError): incident_filer.issue_body(row_cnt, token=num_tok)
        calls, run = self._runner()
        st_cnt = self.root / "count-tok.json"
        self.assertEqual(incident_filer.poll([row_cnt], state_file=st_cnt, token=num_tok), [])
        self.assertIsNone(incident_filer.file(row_cnt, state_file=st_cnt, runner=run, token=num_tok))
        self.assertEqual(calls, [])
        pct_tok = "opaque/read?token=9"
        row_pct = {**base, "bundle": {**base["bundle"], "actual": "leaked %6fpaque%2fread%3Ftoken%3d9"}}
        with self.assertRaises(ValueError): incident_filer.issue_body(row_pct, token=pct_tok)
        self.assertEqual(incident_filer.poll([row_pct], state_file=self.root / "pct.json", token=pct_tok), [])
        self.assertIsNone(incident_filer.file(row_pct, state_file=self.root / "pct.json", runner=run, token=pct_tok))
        self.assertNotIn(pct_tok, incident_filer._scrub("err opaque%2fread%3Ftoken%3d9", pct_tok))
        self.assertNotIn("opaque%2f", incident_filer._scrub("err opaque%2fread%3Ftoken%3d9", pct_tok))
        self.assertNotIn("ghp_secret", incident_filer._scrub("err ghp%5Fsecret1234567890"))
        tok_q = 'tok"quote\\slash'
        row_q = {**base, "bundle": {**base["bundle"], "posts": [{"text": f"leaked {tok_q}"}]}}
        self.assertEqual(incident_filer.poll([row_q], state_file=self.root / "q.json", token=tok_q), [])
        self.assertIsNone(incident_filer.file(row_q, state_file=self.root / "q.json", runner=run, token=tok_q))
        rec_tok = "persisted-secret-token"
        st_rec = self.root / "persisted-rec.json"
        st_rec.write_text(json.dumps({"last_poll": 0.0, "seen": {
            rec_tok: {"pending": True, "kind": "canary_failed", "first_seen_at": base["firstSeenAt"], "filed_at": 100.0, "started": False},
            "ok:1": {"pending": True, "kind": rec_tok, "first_seen_at": base["firstSeenAt"], "filed_at": 100.0, "started": False},
            "ok:2": {"issue": 888, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/888", "kind": rec_tok, "first_seen_at": base["firstSeenAt"], "filed_at": 100.0, "started": False},
        }}))
        gh_hit = lambda cmd, timeout=120: SimpleNamespace(returncode=0, stdout=json.dumps([
            {"number": 887, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/887", "body": f"<!-- incident-id: {rec_tok} -->\nbody", "createdAt": "2026-12-04T15:30:00Z"},
            {"number": 889, "url": "https://github.com/shyamsivakumar/alpha-agent/issues/889", "body": "<!-- incident-id: ok:1 -->\nbody", "createdAt": "2026-12-04T15:30:00Z"},
        ]), stderr="") if cmd[0] == "gh" else run(cmd, timeout=timeout)
        self.assertEqual(incident_filer.reconcile_pending(state_file=st_rec, runner=gh_hit, now=600.0, token=rec_tok), [])
        res_retry = incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", token=rec_tok, state_file=st_rec, now=700.0, opener=lambda r, timeout=10: io.BytesIO(b'{"incidents":[]}'), runner=gh_hit)
        self.assertEqual((len(res_retry), res_retry[0]["started"], calls), (1, False, []))
        after = json.loads(st_rec.read_text())["seen"]
        self.assertTrue(after[rec_tok]["pending"] and after["ok:1"]["pending"] and not after["ok:2"]["started"])
        self.assertNotIn(rec_tok, json.dumps(list(incident_filer.journal.recent_rows())))
        with patch.dict(os.environ, {"PAPER_INTERNAL_READ_TOKEN": "env-kind-secret"}):
            row_env = {**base, "kind": "env-kind-secret"}
            c_env, r_env = self._runner()
            self.assertEqual(incident_filer.incident_pass(url="http://127.0.0.1:8787/internal/incidents", state_file=self.root / "env-kind.json", now=800.0, opener=lambda r, timeout=10: io.BytesIO(json.dumps({"incidents": [row_env]}).encode()), runner=r_env), [])
            self.assertEqual(c_env, [])
