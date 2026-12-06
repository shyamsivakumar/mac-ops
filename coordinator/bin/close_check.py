"""The close checklist: what the coordinator reads before it closes a ticket.

Four items, each answered from the merged pull request and its ticket:

1. scope: every changed file is inside the ticket's stated scope.
2. proof file: the pull request carries its repo's own check evidence. In
   mac-ops that is a proof file (MO-1065), in strategy-replay-workbench a
   `success` `srw/agent-check` status on the head, elsewhere a
   `Builder check: PASS <head sha>` line in the pull request body.
3. checks: every check the mac-ops proof file lists is `passed`.
4. cost note: when the MO-1068 cost report exists, the pull request body
   carries a cost note.

A failing item sends the work back to its builder with the failing item
named, and leaves the ticket open. The checklist reads the merged pull
request through `gh`, so it answers from the same head the gate reviewed.
"""
import argparse
import os
import subprocess
import sys

# The modules below live next to this file. A caller that loads this file
# by path does not put that directory on the path.
_BIN_DIR = os.path.dirname(os.path.abspath(__file__))
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

if __package__:
    from . import core_policy
else:
    import core_policy
import gate_policy
import gh_gateway
import prompt_paths
import proof_file

GH_TIMEOUT = 60
PROOF_NAME = proof_file.PROOF_NAME
MAC_OPS_REPO = core_policy.MAC_OPS_REPO
MAC_OPS_MODULE_REGISTRIES = core_policy.MAC_OPS_MODULE_REGISTRIES
SRW_REPO, SRW_CHECK_CONTEXT = core_policy.SRW_REPO, core_policy.SRW_CHECK_CONTEXT
MAC_OPS_CHECK_CONTEXT, REVERT_TITLE, FULL_SHA = core_policy.MAC_OPS_CHECK_CONTEXT, core_policy.REVERT_TITLE, core_policy.FULL_SHA
CHECKED_COMMIT, COST_REPORT, COST_NOTE = core_policy.CHECKED_COMMIT, core_policy.COST_REPORT, core_policy.COST_NOTE
TICKET_KEY, ISSUE_REF = core_policy.TICKET_KEY, core_policy.ISSUE_REF
_NOT_IN_PATH, PATH_TOKEN = core_policy._NOT_IN_PATH, core_policy.PATH_TOKEN
_FILE_END, FILE_TOKEN = core_policy._FILE_END, core_policy.FILE_TOKEN
URL_SPAN, DOCKERFILE_TOKEN, token_text = core_policy.URL_SPAN, core_policy.DOCKERFILE_TOKEN, core_policy.token_text

STANDING_INSTRUCTION, OPEN_QUESTIONS = core_policy.STANDING_INSTRUCTION, core_policy.OPEN_QUESTIONS

PASS, FAIL, SKIPPED = core_policy.PASS, core_policy.FAIL, core_policy.SKIPPED

SEGMENT, OUT_MARKERS, PROHIBITION, WITHOUT_CLAUSE = core_policy.SEGMENT, core_policy.OUT_MARKERS, core_policy.PROHIBITION, core_policy.WITHOUT_CLAUSE
HEADING, SCOPE_HEADING, EXCLUSION_HEADING = core_policy.HEADING, core_policy.SCOPE_HEADING, core_policy.EXCLUSION_HEADING
SENTENCE, CODE_FENCE, markdown_section = core_policy.SENTENCE, core_policy.CODE_FENCE, core_policy.markdown_section
_inline_code_spans, _in_spans, _split_sentences = core_policy._inline_code_spans, core_policy._in_spans, core_policy._split_sentences

scope_texts, strip_token, scope_tokens = core_policy.scope_texts, core_policy.strip_token, core_policy.scope_tokens

DOTFILE_TOKEN, EXT_EXCLUSION, BACKTICK_TOKEN = core_policy.DOTFILE_TOKEN, core_policy.EXT_EXCLUSION, core_policy.BACKTICK_TOKEN
BARE_EXCLUSION_FILE, STANDALONE_EXCLUSION, EXCLUSION_NOOPS = core_policy.BARE_EXCLUSION_FILE, core_policy.STANDALONE_EXCLUSION, core_policy.EXCLUSION_NOOPS
_REMOVE_BEFORE, _REMOVE_AFTER, _PATH_PART = core_policy._REMOVE_BEFORE, core_policy._REMOVE_AFTER, core_policy._PATH_PART
_provides_tokens, exclusion_tokens = core_policy._provides_tokens, core_policy.exclusion_tokens


token_matches_any, evidence_dir, in_evidence = core_policy.token_matches_any, core_policy.evidence_dir, core_policy.in_evidence
in_scope, is_test_file, named_sources = core_policy.in_scope, core_policy.is_test_file, core_policy.named_sources
token_matches, names_a_scope, _is_coordinator_bin_module = core_policy.token_matches, core_policy.names_a_scope, core_policy._is_coordinator_bin_module


def item_scope(body, files, evidence="", error="", *, strict=True, added=(), repo=MAC_OPS_REPO):
    """Item 1: the diff stays inside the ticket's stated scope."""
    return core_policy.item_scope(body, files, evidence, error, strict=strict, added=added, repo=repo, scope_texts_fn=scope_texts, scope_tokens_fn=scope_tokens, exclusion_tokens_fn=exclusion_tokens)


PIPE_SPLIT, PROOF_HEADERS, REVERT_PROOF_HEADERS, RESULT_LINE = (
    core_policy.PIPE_SPLIT, core_policy.PROOF_HEADERS, core_policy.REVERT_PROOF_HEADERS, core_policy.RESULT_LINE)
changed_proof, item_proof, latest_status = core_policy.changed_proof, core_policy.item_proof, core_policy.latest_status
item_agent_check, item_checks_skipped = core_policy.item_agent_check, core_policy.item_checks_skipped
split_cells, proof_rows, item_checks, item_cost = (
    core_policy.split_cells, core_policy.proof_rows, core_policy.item_checks, core_policy.item_cost)
failures, blocking, report = core_policy.failures, core_policy.blocking, core_policy.report
ticket_key, issue_of, _revert_receipt = core_policy.ticket_key, core_policy.issue_of, core_policy._revert_receipt


def checklist(body, pr_body, files, proof_state, proof_text, proof_path, report_state, report_detail="", proof_detail="", scope_files=None, scope_error="", repo_items=None, *, strict_scope=True, scope_override=None, pr_title="", added_files=(), repo=MAC_OPS_REPO):
    """The four items, in the order the checklist reads them."""
    return core_policy.checklist(body, pr_body, files, proof_state, proof_text, proof_path, report_state, report_detail, proof_detail, scope_files, scope_error, repo_items, strict_scope=strict_scope, scope_override=scope_override, pr_title=pr_title, added_files=added_files, repo=repo, scope_fn=item_scope, section_fn=markdown_section, closing_refs_fn=gate_policy.partial_closing_refs)


def gh_json(args, timeout=GH_TIMEOUT, *, optional=False, fresh=True):
    return gh_gateway.read_json(args, timeout=timeout, optional=optional, fresh=fresh)


def report_state(repo, ref):
    """Does the cost report exist, and did the lookup answer?

    Three answers: the report exists, the report does not exist, or the
    lookup did not answer. A timeout, a permission error and a GitHub
    service error are all the third one, and the third one is never a
    confirmed absence.
    """
    args = ["api", f"repos/{repo}/contents/{COST_REPORT}?ref={ref}"]
    try:
        result = gh_gateway.run(["gh", *args], timeout=GH_TIMEOUT, fresh=True)
    except subprocess.TimeoutExpired:
        return "unknown", f"the read timed out after {GH_TIMEOUT}s"
    except OSError as exc:
        return "unknown", str(exc)
    return core_policy.classify_report_state(result.returncode, result.stderr)


FILE_PAGES, _tree_delta = core_policy.FILE_PAGES, core_policy.tree_delta


def fetch_files(repo, pr, expected=None, *, added=None):
    """The files a pull request changes, and the path a rename came from."""
    return core_policy.collect_pr_files(lambda page: gh_json(["api", f"repos/{repo}/pulls/{pr}/files?per_page=100&page={page}"]), expected, added=added, max_pages=FILE_PAGES)


def fetch_statuses(repo, head):
    return gh_json(["api", f"repos/{repo}/commits/{head}/statuses?per_page=100"])


def _revert_api(repo, endpoint):
    return gh_json(["api", f"repos/{repo}/{endpoint}"])


def _merge_base(repo, base, head):
    return core_policy.merge_base_sha(base, head, lambda ep: _revert_api(repo, ep))


def _inverse_revert(pr, repo, proof_path=None, checked=None):
    return core_policy.evaluate_inverse_revert(pr, lambda ep: _revert_api(repo, ep), proof_path=proof_path, checked=checked, tree_entries_fn=prompt_paths.tree_entries, merge_base_fn=lambda b, h: _merge_base(repo, b, h), tree_delta_fn=_tree_delta)


def pure_revert_of(pr, repo=MAC_OPS_REPO):
    """Return the merged PR number if this PR's pinned diff is its exact inverse."""
    inverse = _inverse_revert(pr, repo)
    return inverse[0] if inverse else None


def _revert_proof(repo, head, path, state, change, status_reader):
    if state == proof_file.MISSING and change and change[1] is None:
        try:
            statuses = (status_reader or fetch_statuses)(repo, head)
            status = latest_status(statuses, MAC_OPS_CHECK_CONTEXT)
            check_state = status.get("state") if status else "missing"
        except (RuntimeError, OSError, ValueError, TypeError, AttributeError):
            check_state = "unreadable"
        return core_policy.revert_proof_items(head, path, state, check_state, context=MAC_OPS_CHECK_CONTEXT)
    return core_policy.revert_proof_items(head, path, state)


def _check_provided_files(scope, body, repo, head):
    provided = _provides_tokens(body)
    if not provided:
        return
    required, unscoped_paths = core_policy.provided_file_targets(body, provided)
    if not required and not unscoped_paths:
        return
    try:
        tree = (prompt_paths.tree_paths(lambda ep: core_policy.validate_git_tree_listing(gh_json(["api", ep])), repo, head)
                if FULL_SHA.fullmatch(head or "") else None)
    except (OSError, RuntimeError, ValueError):
        tree = None
    core_policy.apply_provided_files_result(
        scope, None if tree is None else core_policy.missing_provided_files(required, unscoped_paths, tree))


def run_check(repo, pr, issue=None, reader=None, status_reader=None):
    """Run the checklist on a merged pull request."""
    pull = gh_json(["pr", "view", str(pr), "-R", repo, "--json",
                    "state,baseRefOid,headRefOid,body,mergeCommit,title,changedFiles"])
    head, merge, number, pr_title = core_policy.extract_pr_metadata(pull, issue, issue_of_fn=issue_of)
    added_files = set()
    files, scope_files, files_error = fetch_files(repo, pr, pull.get("changedFiles"), added=added_files)
    body, title = core_policy.extract_ticket_metadata(gh_json(["issue", "view", str(number), "-R", repo, "--json", "body,title"]) if number is not None else None, pr_title)
    proof_path, (is_mac_ops, _) = proof_file.path_for(ticket_key(title), number), core_policy.classify_check_repo(repo)
    state, text, revert, repo_items = core_policy.resolve_repo_proof(
        repo, pull, head, merge, proof_path, scope_files, files_error, read_proof=reader or (lambda p, r: proof_file.fetch(repo, p, r)),
        inverse_revert_fn=lambda ch: _inverse_revert(pull, repo, proof_path, ch), revert_proof_fn=lambda st, ch: _revert_proof(repo, head, proof_path, st, ch, status_reader),
        read_statuses=lambda: (status_reader or fetch_statuses)(repo, head), revert_receipt_fn=_revert_receipt, item_proof_fn=item_proof, item_agent_check_fn=item_agent_check, item_checks_skipped_fn=item_checks_skipped)
    state, text, proof_detail, proof_unknown = core_policy.resolve_proof_change(state, text, files, proof_path, files_error, changed_proof_fn=changed_proof)
    report, report_detail = (("absent", "") if not is_mac_ops else (report_state(repo, merge) if reader is None else core_policy.reader_report_state(reader(COST_REPORT, merge)[0])))
    items = checklist(body, pull.get("body") or "", files, state, text, proof_path, report, report_detail, proof_detail, scope_files, files_error, repo_items, strict_scope=is_mac_ops, scope_override=core_policy.revert_scope_override(revert), pr_title=pr_title, added_files=added_files, repo=repo)
    if is_mac_ops and not revert:
        _check_provided_files(items[0], body, repo, head)
    return core_policy.finalize_check_result(repo, pr, number, merge, files, items, proof_unknown)


def main(argv=None):
    parser = argparse.ArgumentParser(description="The close checklist for a merged pull request.")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--issue", type=int)
    args = parser.parse_args(argv)
    try:
        lines, code = core_policy.render_close_check_output(args.repo, args.pr, run_check(args.repo, args.pr, args.issue), blocking_fn=blocking)
    except RuntimeError as exc:
        lines, code = core_policy.render_close_check_error(exc)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
