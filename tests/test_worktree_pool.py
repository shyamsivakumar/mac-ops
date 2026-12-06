from pathlib import Path
import runpy
PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1913/worktree_pool_proof.py"
WorktreePoolTests = runpy.run_path(str(PROOF))["WorktreePoolTests"]
FAST_CORE_PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1913/fast_core_proof.py"
FastCoreTests = runpy.run_path(str(FAST_CORE_PROOF))["FastCoreTests"]
FAST_CORE_HARDENING_PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1913/fast_core_hardening_proof.py"
FastCoreHardeningTests = runpy.run_path(str(FAST_CORE_HARDENING_PROOF))["FastCoreHardeningTests"]
