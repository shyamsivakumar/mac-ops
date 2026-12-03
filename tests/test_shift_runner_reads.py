from pathlib import Path
import runpy

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1653/shift_runner_reads_proof.py"
ShiftRunnerReads = runpy.run_path(str(PROOF))["ShiftRunnerReads"]
