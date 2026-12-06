#!/usr/bin/env python3
"""Warm per-repo worktree pool with dependency setup and origin/main refresh."""
from __future__ import annotations

import os
from pathlib import Path
import sys

if __package__:
    from . import core_runner
else:
    _BIN_DIR = str(Path(__file__).resolve().parent)
    if _BIN_DIR not in sys.path:
        sys.path.insert(0, _BIN_DIR)
    import core_runner

FLAG_ENV = core_runner.FLAG_ENV
OFF_VALUES = core_runner.OFF_VALUES
DEFAULT_POOL_DIR = core_runner.DEFAULT_POOL_DIR
DEFAULT_BASE_REF = core_runner.DEFAULT_BASE_REF
SHARED_INSTALLER = core_runner.SHARED_INSTALLER
SHA_RE = core_runner.SHA_RE
SLOT_RE = core_runner.SLOT_RE
DEPS_MAP = core_runner.DEPS_MAP

is_enabled = core_runner.is_enabled
_git = core_runner._git
_validate_repo = core_runner._validate_repo
_resolve_sha = core_runner._resolve_sha
_pool_root = core_runner._pool_root
_pool_lock = core_runner._pool_lock
_expected_deps = core_runner._expected_deps
_deps_clean = core_runner._deps_clean
_remove = core_runner._remove
_slot_valid = core_runner._slot_valid
_provision = core_runner._provision
_assert_new_branch = core_runner._assert_new_branch
refresh = core_runner.refresh
take = core_runner.take

__all__ = [
    "DEFAULT_BASE_REF", "DEFAULT_POOL_DIR", "DEPS_MAP", "FLAG_ENV",
    "OFF_VALUES", "SHARED_INSTALLER", "SHA_RE", "SLOT_RE",
    "_expected_deps", "_pool_root", "is_enabled", "os", "refresh", "take",
]
