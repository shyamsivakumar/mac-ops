from pathlib import Path
import runpy

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1656/canary_proof.py"
RunnerWriteBoundary = runpy.run_path(str(PROOF))["RunnerWriteBoundary"]
