"""The test package.

Importing it puts the fake `gh` first on PATH and points the gh usage log,
the gh cache and the skip log at a temp directory, so a run of the suite
never spends the live quota and never appends a fixture row to the live
logs. The environment is set here, once, so every test module inherits it
without a per-test edit.
"""
import importlib
import importlib.abc
import importlib.util
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
BIN = TESTS_DIR.parent / "coordinator" / "tools"

# Routing mechanics (fallback order, vendor split, quota re-routing) are tested against a fixed multi-model pool.
# Production coordinator/models.json is Neon builds and Opus 5.5 reviews only (Shyam 2026-12-07); its own pools
# are pinned by tests/test_models_neon_opus_proof.py. A test that wants production sets COORDINATOR_MODELS itself.
import os as _os
_os.environ.setdefault("COORDINATOR_MODELS", str(TESTS_DIR / "fixtures" / "models_routing.json"))

_loader = SourceFileLoader("gh_isolation", str(BIN / "gh_isolation.py"))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
_isolation = importlib.util.module_from_spec(_spec)
_loader.exec_module(_isolation)
_isolation.install()


class _LegacyCaseLoader(importlib.abc.Loader):
    def __init__(self, target):
        self._target = target

    def create_module(self, spec):
        return importlib.import_module(self._target)

    def exec_module(self, module):
        pass


class _LegacyCaseFinder(importlib.abc.MetaPathFinder):
    """Redirect legacy `tests.test_<name>` (and bare `test_<name>`) imports to `tests.case_<name>`."""

    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith("tests.test_"):
            stem = fullname[len("tests.test_"):]
        elif fullname.startswith("test_") and "." not in fullname and str(TESTS_DIR) in sys.path:
            stem = fullname[len("test_"):]
        else:
            return None
        if "." in stem or (TESTS_DIR / f"test_{stem}.py").is_file():
            return None
        if not (TESTS_DIR / f"case_{stem}.py").is_file():
            return None
        return importlib.util.spec_from_loader(fullname, _LegacyCaseLoader(f"tests.case_{stem}"))


if not any(isinstance(finder, _LegacyCaseFinder) for finder in sys.meta_path):
    sys.meta_path.append(_LegacyCaseFinder())


def __getattr__(name):
    if name.startswith("test_"):
        stem = name[len("test_"):]
        if (TESTS_DIR / f"case_{stem}.py").is_file():
            return importlib.import_module(f"tests.case_{stem}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
