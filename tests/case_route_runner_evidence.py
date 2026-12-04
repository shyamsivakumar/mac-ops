from pathlib import Path
from runpy import run_path

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1654/route_runner_evidence_proof.py"
RunnerEvidenceTest = run_path(str(PROOF))["RunnerEvidenceTest"]
