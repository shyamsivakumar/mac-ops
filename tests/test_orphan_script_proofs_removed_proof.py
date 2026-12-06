"""Proof that the six orphan scripts/proof_* files are deleted with zero tracked callers."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import part_map_check

SELF_REL = "tests/test_orphan_script_proofs_removed_proof.py"
DELETED_ORPHAN_PROOFS = (
    "proof_clove_worktrees.py",
    "proof_coordinator_home.py",
    "proof_gate_brief_sizes.py",
    "proof_local_only_code.py",
    "proof_verdict_class.py",
    "proof_ticket_size.sh",
)


def _tracked_files() -> list[str]:
    raw = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        stderr=subprocess.PIPE,
        timeout=30,
    )
    return [entry for entry in raw.decode("utf-8", "surrogateescape").split("\0") if entry]


class TestOrphanScriptProofsRemoved(unittest.TestCase):
    def test_deleted_orphan_proof_scripts_absent(self) -> None:
        scripts_dir = ROOT / "scripts"
        for basename in DELETED_ORPHAN_PROOFS:
            self.assertFalse(
                (scripts_dir / basename).exists(),
                f"scripts/{basename} must be deleted",
            )
        remaining = sorted(p.name for p in scripts_dir.glob("proof_*") if p.is_file())
        self.assertEqual(remaining, [], f"unexpected scripts/proof_* files remain: {remaining}")

    def test_no_tracked_runtime_or_test_references_remain(self) -> None:
        tracked = _tracked_files()
        deleted_paths = {f"scripts/{name}" for name in DELETED_ORPHAN_PROOFS}
        still_tracked = sorted(deleted_paths & set(tracked))
        self.assertEqual(still_tracked, [], f"deleted proof scripts still tracked: {still_tracked}")

        tokens = tuple(dict.fromkeys(DELETED_ORPHAN_PROOFS + tuple(Path(name).stem for name in DELETED_ORPHAN_PROOFS)))
        hits: list[tuple[str, str]] = []
        for rel in tracked:
            if rel == SELF_REL or rel.startswith("evidence/"):
                continue
            path = ROOT / rel
            if not path.is_file():
                continue
            data = path.read_bytes()
            if b"\x00" in data:
                continue
            text = data.decode("utf-8", "replace")
            for token in tokens:
                if token in text:
                    hits.append((rel, token))
        self.assertEqual(hits, [], f"tracked files still reference deleted scripts/proof_* files: {hits}")

    def test_part_map_check_passes(self) -> None:
        self.assertEqual(part_map_check.main([]), 0)  # type: ignore[no-untyped-call]


if __name__ == "__main__":
    unittest.main()
