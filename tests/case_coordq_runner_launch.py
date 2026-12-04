from pathlib import Path
import runpy

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1651/runner_launch_proof.py"
CoordqRunnerLaunchProof = runpy.run_path(str(PROOF))["CoordqRunnerLaunchProof"]
