from pathlib import Path
import runpy
PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1913/worktree_pool_proof.py"
WorktreePoolTests = runpy.run_path(str(PROOF))["WorktreePoolTests"]
