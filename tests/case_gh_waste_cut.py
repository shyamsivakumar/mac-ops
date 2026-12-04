from pathlib import Path
from runpy import run_path

EVIDENCE = Path(__file__).resolve().parents[1] / "evidence/MO-1751"
GitHubUsageProof = run_path(str(EVIDENCE / "prove_gh_waste_cut.py"))["GitHubUsageProof"]
QuotaAndLoginProof = run_path(str(EVIDENCE / "prove_quota_report.py"))["QuotaAndLoginProof"]
