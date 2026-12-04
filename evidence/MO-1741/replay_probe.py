import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, "coordinator/bin")
import tick_health

popen = subprocess.Popen
observed = []

def capture(argv, **kwargs):
    proc = popen(argv, **kwargs)
    if argv[0] == "/usr/bin/sandbox-exec":
        communicate = proc.communicate
        def read(*args, **kw):
            out, err = communicate(*args, **kw)
            rows = out.splitlines()
            failed = [line.split(":", 1)[0] for line in rows if line.startswith("FAIL ")]
            observed.append((proc.returncode, "PASS journal-migration" in rows, sum(line.startswith("PASS ") for line in rows), failed))
            return out, err
        proc.communicate = read
    return proc

def git(ref):
    return subprocess.check_output(["git", "rev-parse", ref], text=True, timeout=15).strip()

with patch.object(subprocess, "Popen", side_effect=capture):
    assert tick_health.attribute_selftest_failure(Path.cwd(), git("HEAD^1"), git("HEAD"), "FAIL journal-migration: fixture probe") is None
print(f"Sandboxed overnight from {git('HEAD')}: {observed}")
assert len(observed) == 1 and observed[0][1]
