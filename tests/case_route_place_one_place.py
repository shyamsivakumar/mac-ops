from pathlib import Path
import runpy

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1649/route_place_proof.py"
proof = runpy.run_path(str(PROOF))
RoutePlacementTests = proof["RoutePlacementTests"]
PlacementQueueProof = proof["PlacementQueueProof"]
