"""The proof file a pull request carries, read for the gate brief."""
from __future__ import annotations

if __package__:
    from . import core_gh
else:
    import core_gh

gh_gateway = core_gh.gh_gateway
PROOF_NAME = core_gh.PROOF_NAME
DEFAULT_PROOF = core_gh.DEFAULT_PROOF
FOUND = core_gh.FOUND
MISSING = core_gh.MISSING
UNREADABLE = core_gh.UNREADABLE

path_for = core_gh.proof_path_for
section = core_gh.proof_section


def fetch(repo, path, head):
    if gh_gateway is core_gh.gh_gateway:
        return core_gh.fetch_proof(repo, path, head)
    return core_gh.fetch_proof(repo, path, head, run=gh_gateway.run)


__all__ = [
    "DEFAULT_PROOF",
    "FOUND",
    "MISSING",
    "PROOF_NAME",
    "UNREADABLE",
    "fetch",
    "gh_gateway",
    "path_for",
    "section",
]
