import io
import runpy
import sys
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

root = Path(__file__).resolve().parents[2] if len(sys.argv) == 1 else Path(sys.argv[1])
sys.path.insert(0, str(root / "coordinator/bin"))
size = runpy.run_path(str(root / "coordinator/bin/ticket"))["cmd_size"]
repo = "shyamsivakumar/mac-ops"


def size_result(name, scope, repo="shyamsivakumar/mac-ops"):
    config = {"repos": {repo: {"key": "MO"}}}
    diff = {"filename": name, "status": "modified", "additions": 1, "deletions": 1}
    lookup = Mock(return_value=scope)
    with patch.dict(size.__globals__, load_config=lambda: config, diff_files=lambda _: [diff],
                    ticket_scope_files=lookup), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        try:
            size(SimpleNamespace(repo=repo, issue=1751, base="origin/main"))
        except SystemExit as exc:
            return exc.code, lookup.call_count
    return 0, lookup.call_count


cases = (
    ("runtime only", "coordinator/bin/ticket", set(), (0, 0)),
    ("own receipt", "evidence/MO-1751/check-proof.md", set(), (0, 0)),
    ("named existing test", "tests/test_owned.py", {"tests/test_owned.py"}, (0, 1)),
    ("unscoped existing test", "tests/test_other.py", set(), (1, 1)),
)
for label, file, scope, expected in cases:
    actual = size_result(file, scope)
    assert actual == expected, (label, actual, expected)
    print(f"{label}: exit={actual[0]}, issue reads={actual[1]}")

product = size_result("tests/test_existing.py", {"tests/test_existing.py"}, repo="shyamsivakumar/alpha-agent")
assert product == (1, 0), product
print("product existing test: exit=1, issue reads=0")
