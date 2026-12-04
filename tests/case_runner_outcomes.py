from pathlib import Path
import runpy

globals().update({name: case for name, case in runpy.run_path(str(
    Path(__file__).resolve().parents[1] / "evidence/MO-1657/runner_outcomes_proof.py"
)).items() if name.startswith("RunnerOutcome")})
