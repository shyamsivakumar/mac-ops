from pathlib import Path
import runpy

PROOF = Path(__file__).resolve().parents[1] / "evidence/MO-1664/runner_ticket_proof.py"
RunnerTicketProof = runpy.run_path(str(PROOF))["RunnerTicketProof"]
