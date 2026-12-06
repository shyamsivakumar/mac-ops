#!/usr/bin/env python3
from __future__ import annotations

import subprocess
import sys

if __package__:
    from . import core_gh
else:
    import core_gh

journal = core_gh.journal
REFS = core_gh.REFS
LANE_EV = core_gh.LANE_EV
STATE = core_gh.STATE
TICKETS = core_gh.TICKETS
LOOKBACK = core_gh.LOOKBACK
LIMIT = core_gh.LIMIT
_REQUIRED_HEALTH_TICKS = core_gh._REQUIRED_HEALTH_TICKS

watched_repos = core_gh.watched_repos
gh_merged = core_gh.gh_merged
classify_path = core_gh.classify_path
post_merge_watch = core_gh.post_merge_watch
revert_merge = core_gh.revert_merge


def emit_merged_once(repo, number, head, ticket, fields, now=None):
    if journal is core_gh.journal:
        return core_gh.emit_merged_once(repo, number, head, ticket, fields, now)
    return journal.emit("merged", "merge_watch", repo=repo, pr=number, head=head, ticket=ticket, **fields)


def run_watch(state_path=STATE, lookback_days=LOOKBACK, dry_run=False, now=None, run=subprocess.run, repos=None):
    return core_gh.run_watch(
        state_path=state_path, lookback_days=lookback_days, dry_run=dry_run, now=now, run=run, repos=repos,
        emit=emit_merged_once, fetch_merged=gh_merged, load_repos=watched_repos,
    )


def main(argv=None):
    return core_gh.merge_watch_main(argv)


if __name__ == "__main__":
    sys.exit(main())
