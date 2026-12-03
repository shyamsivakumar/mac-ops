from pathlib import Path
from runpy import run_path

PROOF_PATH = Path(__file__).resolve().parents[1] / "evidence/MO-1751/prove_api_floor.py"
FloorPriorityTest = run_path(str(PROOF_PATH))["FloorPriorityTest"]
