from pathlib import Path
import runpy

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1910/amp_launch_failures_proof.py"
AmpLaunchFailureTests = runpy.run_path(str(PROOF))["AmpLaunchFailureTests"]
