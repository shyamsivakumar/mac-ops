from pathlib import Path
from runpy import run_path

FloorPriorityTest = run_path(str(Path(__file__).resolve().parents[1] / "evidence/MO-1751/prove_api_floor.py"))[
    "FloorPriorityTest"
]
