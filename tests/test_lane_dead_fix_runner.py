from pathlib import Path
import runpy

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1666/lane_dead_fix_runner_proof.py"
proof = runpy.run_path(str(PROOF))
EnabledIdleSettlement = proof["EnabledIdleSettlement"]
LaneDeadFixRunner = proof["LaneDeadFixRunner"]
