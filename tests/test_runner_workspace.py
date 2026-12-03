from pathlib import Path
import runpy

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1655/runner_workspace_proof.py"
RunnerWorkspaceTest = runpy.run_path(str(PROOF))["RunnerWorkspaceTest"]
