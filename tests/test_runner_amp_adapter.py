from pathlib import Path
import runpy

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1648/amp_adapter_proof.py"
AmpAdapterProof = runpy.run_path(str(PROOF))["AmpAdapterProof"]
