import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.history_store_proof import query


class HistoryStoreTest(unittest.TestCase):
    def test_history_contract(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            store = root / "store"
            journal = root / "events-2026-12.jsonl"
            journal.write_text('{"event":"load","thread":"native","ticket":1714}\n{broken\n'
                               '{"event":"new_type","thread":"native","ticket":"alarm"}\n')
            metadata = store / "owners/me/sessions/one/metadata.json"
            metadata.parent.mkdir(parents=True)
            metadata.write_text('{"schema":"seshi/metadata/1","status":"stored","head":"trace",'
                                '"native_session_id":"native","session_id":"one"}')
            sources = {"journal_dir": root, "seshi_dir": store}
            before = journal.read_bytes(), metadata.read_bytes()
            backends = {"seshi": (sqlite3.Error, sqlite3.Warning), "sqlite": (sqlite3.Error, sqlite3.Warning)}
            if importlib.util.find_spec("duckdb"):
                import duckdb
                backends["duckdb"] = (duckdb.Error, ValueError)
            for backend, errors in backends.items():
                options = dict(sources, config={"historyStore": backend})
                self.assertEqual(query("SELECT event, ticket, session_id FROM journal "
                                       "JOIN sessions ON thread=native_session_id ORDER BY row_id",
                                       **options), [("load", "1714", "one"), ("new_type", "alarm", "one")], backend)
                for sql in ("INSERT INTO journal(event) VALUES ('x')", "UPDATE sessions SET source='x'",
                            "DELETE FROM journal", "ATTACH DATABASE ':memory:' AS other", "SELECT 1; SELECT 2"):
                    with self.subTest(backend=backend, sql=sql), self.assertRaises(errors):
                        query(sql, **options)
            self.assertEqual(query("SELECT count(*) FROM sessions", config={"historyStore": "off"},
                                   **sources), [(0,)])
            self.assertEqual((journal.read_bytes(), metadata.read_bytes()), before)
            with self.assertRaisesRegex(ValueError, "Unknown historyStore backend 'other'"):
                query("SELECT 1", config={"historyStore": "other"}, **sources)
            with self.assertWarnsRegex(RuntimeWarning, "Seshi store absent.*journal only"):
                self.assertEqual(query("SELECT count(*) FROM journal", config={},
                                       journal_dir=root, seshi_dir=root / "absent"), [(2,)])
