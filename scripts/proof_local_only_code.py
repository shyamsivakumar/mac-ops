#!/usr/bin/env python3
"""Proof that install_coordinator.unsourced_code exempts local set-alpha-*.sh env scripts."""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import install_coordinator as ic

with tempfile.TemporaryDirectory(prefix="proof-local-only-") as td:
    coord = Path(td)
    for name in ("set-posthog.sh", "set-posthog-prod.sh", "set-alpha-staging-vars.sh", "rogue.sh", "stray.py"):
        (coord / name).write_text("#!/bin/sh\n")
    found = ic.unsourced_code(ROOT, coord)
    assert found == ["rogue.sh", "stray.py"], f"unexpected unsourced_code: {found}"
    print("proof_local_only_code: ok", found)
