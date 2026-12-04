import runpy
from pathlib import Path
PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1789/dispatch_proof.py"
DispatchPassBoundedTests = runpy.run_path(str(PROOF))["DispatchPassBoundedTests"]
