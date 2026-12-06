"""Thin compatibility shim over Tier-0 core_runner shadow Runner."""
from __future__ import annotations
from pathlib import Path
import sys

if __package__:
    from . import core_runner
else:
    if (d := str(Path(__file__).resolve().parent)) not in sys.path: sys.path.insert(0, d)
    import core_runner

journal, sqlite3 = core_runner.journal, core_runner.sqlite3
_workspace_enabled, Runner = core_runner._workspace_enabled, core_runner.Runner
__all__ = ["Runner", "_workspace_enabled", "journal", "sqlite3"]
