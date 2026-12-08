"""The changed paths that decide a pull request waits for Shyam (thin shim onto core_gh)."""

import os
import sys

if __package__:
    from . import core_gh
else:
    _BIN_DIR = os.path.dirname(os.path.realpath(__file__))
    if _BIN_DIR not in sys.path: sys.path.insert(0, _BIN_DIR)
    import core_gh

PROMPT_FILE_NAMES, PROMPT_DIRS = core_gh.PROMPT_FILE_NAMES, core_gh.PROMPT_DIRS
HOLD, CLEAR, UNKNOWN = core_gh.HOLD, core_gh.CLEAR, core_gh.UNKNOWN
LOOP_HOLD, DEFAULT_BASE = core_gh.LOOP_HOLD, core_gh.DEFAULT_BASE
TREE_REQUESTS = core_gh.TREE_REQUESTS
is_prompt_path, is_loop_path = core_gh.is_prompt_path, core_gh.is_loop_path
scan_diff, entry_paths, entries_paths = core_gh.scan_diff, core_gh.entry_paths, core_gh.entries_paths
page_entries, prompt_change = core_gh.page_entries, core_gh.prompt_change
list_is_complete, prompt_scan, one_object = core_gh.list_is_complete, core_gh.prompt_scan, core_gh.one_object
core_gh._tree_diff = lambda fetch, repo, base, head: tree_diff(fetch, repo, base, head)


def tree_entries(tree, prefix=""): return core_gh.tree_entries(tree, prefix)
def tree_paths(fetch, repo, ref, requests=None): return core_gh.tree_paths(fetch, repo, ref, requests)
def parse_listing(listing): return core_gh.parse_listing(listing)
def read_listing(fetch, repo, ref, budget, recursive=False): return core_gh.read_listing(fetch, repo, ref, budget, recursive)
def walked_changes(fetch, repo, before, base, after, head, budget): return core_gh.walked_changes(fetch, repo, before, base, after, head, budget)
def changed_paths(before, after): return core_gh.changed_paths(before, after)
def tree_diff(fetch, repo, base, head, requests=None): return core_gh.tree_diff(fetch, repo, base, head, requests)
