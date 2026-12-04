from pathlib import Path
import runpy

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1673/ios_route_proof.py"
IosPlacementTests = runpy.run_path(str(PROOF))["IosPlacementTests"]
HeavyIosHostTests = runpy.run_path(str(PROOF.with_name("ios_heavy_proof.py")))["HeavyIosHostTests"]
