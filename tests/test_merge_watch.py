from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    import merge_watch


class RevertMergeProvided(unittest.TestCase):
    def test_revert_merge_is_available(self):
        self.assertTrue(callable(getattr(merge_watch, "revert_merge", None)))


def _extra_merge_watch(loader):
    proof = Path(__file__).resolve().parents[1] / "evidence/MO-1741/revert_fixture.py"
    return loader.loadTestsFromTestCase(runpy.run_path(str(proof))["RevertMerge"])


def load_tests(loader, standard_tests, pattern):
    from tests import (
        case_conflict_resolver_proof,
        case_coord_tick_pass_merge_routing_proof,
        case_lane_verdict_merge_runner,
        case_merge_pass_conflict,
        case_merge_repo_pr_pass_proof,
        case_merge_watch_proof,
        case_open_refs_win,
        case_partial_merge_not_delivery,
        case_post_merge_heal,
        case_queue_file_callers_proof,
        case_queue_file_callers_ticket_lane,
        case_queue_file_proof,
        case_request_id_grammar,
        case_request_id_lane_merge,
        case_runner_no_merge_push_canary,
        case_verify_fix_proof,
        case_verify_fix_wired_proof,
    )
    from tests._support import domain_load_tests

    return domain_load_tests(
        __name__,
        "MergeDomainTests",
        [
            case_conflict_resolver_proof,
            case_coord_tick_pass_merge_routing_proof,
            case_lane_verdict_merge_runner,
            case_merge_pass_conflict,
            case_merge_repo_pr_pass_proof,
            case_merge_watch_proof,
            case_open_refs_win,
            case_partial_merge_not_delivery,
            case_post_merge_heal,
            case_queue_file_callers_proof,
            case_queue_file_callers_ticket_lane,
            case_queue_file_proof,
            case_request_id_grammar,
            case_request_id_lane_merge,
            case_runner_no_merge_push_canary,
            case_verify_fix_proof,
            case_verify_fix_wired_proof,
        ],
        groups=12,
        extra_loader=_extra_merge_watch,
    )(loader, standard_tests, pattern)
