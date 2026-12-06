from __future__ import annotations

import time

if __package__:
    from . import core_policy
else:
    import core_policy

VOTERS, AGREE, LINE_WINDOW, VOTER_WAIT_HOURS = core_policy.VOTERS, core_policy.AGREE, core_policy.LINE_WINDOW, core_policy.VOTER_WAIT_HOURS
BLOCKING, JSON_VERDICT_ASK = core_policy.BLOCKING, core_policy.JSON_VERDICT_ASK

check_record_count = core_policy.check_record_count
evidence_lines = core_policy.evidence_lines
parse_verdict = core_policy.parse_verdict
read_verdict = core_policy.read_verdict
replied_epoch = core_policy.replied_epoch
vote_threads = core_policy.vote_threads
own_line = core_policy.own_line
counts = core_policy.counts

def voter_args(args, key, paths):
    return core_policy.voter_args(args, key, paths, voters=VOTERS, json_verdict_ask=JSON_VERDICT_ASK)

def overdue(since):
    return core_policy.overdue(since, now=time.time(), wait_hours=VOTER_WAIT_HOURS)

def same(a, b):
    return core_policy.same(a, b, line_window=LINE_WINDOW)

def survivors(finding_lists):
    return core_policy.survivors(finding_lists, agree=AGREE, line_window=LINE_WINDOW)

def merge_reports(reports, head, *, check_names=None):
    return core_policy.merge_reports(reports, head, check_names=check_names, agree=AGREE, line_window=LINE_WINDOW, blocking=BLOCKING)

__all__ = [
    "AGREE", "BLOCKING", "JSON_VERDICT_ASK", "LINE_WINDOW", "VOTERS", "VOTER_WAIT_HOURS",
    "check_record_count", "counts", "evidence_lines", "merge_reports", "overdue",
    "own_line", "parse_verdict", "read_verdict", "replied_epoch", "same",
    "survivors", "vote_threads", "voter_args",
]
