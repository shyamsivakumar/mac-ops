import json
import os
import re
import sqlite3
import warnings
from contextlib import closing
from itertools import islice
from pathlib import Path

if __package__:
    from . import journal, tickets_config
else:
    import journal
    import tickets_config

VERSION = 1
_JOURNAL_FIELDS = ("v", "ts", "event", "actor", *journal.COMMON, "job")
_SESSION_FIELDS = (
    "owner", "archive_id", "session_id", "native_session_id", "format", "source",
    "project", "repo", "branch", "parent_session_id", "created_at", "updated_at", "active_at",
)
_SQLITE_READ = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}


def _journal_rows(root):
    for path in sorted(root.iterdir()):
        if not re.fullmatch(r"events-[0-9]{4}-[0-9]{2}\.jsonl", path.name):
            continue
        with path.open("rb") as stream:
            for number, line in enumerate(stream, 1):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("event"), str):
                    yield (f"{path.name}:{number}", *(row.get(key) for key in _JOURNAL_FIELDS),
                           json.dumps(row.get("data")))


def _session_rows(root):
    if not root.exists():
        warnings.warn(f"Seshi store absent at {root}. Querying the journal only.", RuntimeWarning, stacklevel=3)
        return
    if not root.is_dir():
        raise NotADirectoryError(root)
    for path in sorted(root.glob("owners/*/sessions/*/metadata.json")):
        row = json.loads(path.read_bytes())
        if not isinstance(row, dict) or row.get("schema") != "seshi/metadata/1":
            raise ValueError(f"Unknown Seshi metadata schema at {path}")
        if row.get("status") == "stored" and row.get("head"):
            row.setdefault("format", row.get("agent"))
            yield (*(row.get(key) for key in _SESSION_FIELDS), json.dumps(row.get("models")))


def _connect(use_duckdb):
    if not use_duckdb:
        return sqlite3.connect(":memory:")
    import duckdb

    settings = {"enable_external_access": "false", "temp_directory": "",
                "autoload_known_extensions": "false", "autoinstall_known_extensions": "false"}
    return duckdb.connect(":memory:", config=settings)


def _load(db, table, fields, rows, use_duckdb, types):
    schema = ", ".join(f"{field} {types.get(field, 'TEXT')}" for field in fields)
    db.execute(f"CREATE TABLE {table} ({schema})")
    if use_duckdb:
        values = ", ".join("unnest(?)" for _ in fields)
        while batch := list(islice(rows, 1000)):
            parameters = [[row[index] for row in batch] for index in range(len(fields))]
            db.execute(f"INSERT INTO {table} SELECT {values}", parameters)
    else:
        values = ", ".join("?" for _ in fields)
        db.executemany(f"INSERT INTO {table} VALUES ({values})", rows)


def query(sql, parameters=(), *, config=None, journal_dir=None, seshi_dir=None):
    """Return rows from a read-only SQL query over `journal` and `sessions`."""
    backend = (tickets_config.load() if config is None else config).get("historyStore", "seshi")
    if backend not in ("seshi", "sqlite", "duckdb", "off"):
        raise ValueError(f"Unknown historyStore backend {backend!r}")
    journal_root = Path(journal_dir or os.environ.get("COORD_JOURNAL_DIR") or journal.DEFAULT_DIR).expanduser()
    data_root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    seshi_root = Path(seshi_dir or data_root / "seshi/store").expanduser()
    sessions = iter(()) if backend == "off" else _session_rows(seshi_root)
    use_duckdb = backend == "duckdb"

    with closing(_connect(use_duckdb)) as db:
        if not use_duckdb:
            db.execute("PRAGMA temp_store = MEMORY")
        _load(db, "journal", ("row_id", *_JOURNAL_FIELDS, "data"), _journal_rows(journal_root),
              use_duckdb, {"v": "BIGINT", "ts": "DOUBLE", "pr": "BIGINT"})
        _load(db, "sessions", (*_SESSION_FIELDS, "models"), sessions, use_duckdb, {})
        if use_duckdb:
            db.execute("SET lock_configuration=true")
            statements = db.extract_statements(sql)
            if len(statements) != 1 or statements[0].type.name != "SELECT":
                raise ValueError("History queries require one read-only SELECT")
            return db.execute(statements[0], parameters).fetchall()

        db.execute("PRAGMA query_only = ON")
        db.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in _SQLITE_READ else sqlite3.SQLITE_DENY)
        cursor = db.execute(sql, parameters)
        if cursor.description is None:
            raise ValueError("History queries require one read-only SELECT")
        return cursor.fetchall()
