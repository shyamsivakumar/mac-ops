from pathlib import Path
from runpy import run_path

LearnerLeverTest = run_path(str(Path(__file__).resolve().parents[1] / "evidence/MO-1709/learner-lever-cases.py"))["LearnerLeverTest"]
