"""The changed paths that decide a pull request waits for Shyam.

Shyam's rule, 2026-11-30: a prompt, skill or playbook change merges on its
gate PASS like any other change, and loop code keeps its release label.
Before that, prompt text never auto-merged (2026-11-17, Refs #543), because
nothing in the gate path looked at the paths a pull request changed and the
gate merged one (mac-ops #542). The list lives here once, and both the gate
brief builder and the lane driver read it, so the two cannot disagree about
which pull requests the lane holds.

A path is prompt text when its file name is one of the prompt files or when
one of its directories is a prompt directory. The match is by path, never by
the words in the diff or the ticket. A list that carries loop code as well as
prompt text waits for the loop label: loop code cannot ride a prompt edit past
it.
"""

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
is_prompt_path, is_loop_path = core_gh.is_prompt_path, core_gh.is_loop_path
scan_diff, entry_paths, entries_paths = core_gh.scan_diff, core_gh.entry_paths, core_gh.entries_paths
page_entries, prompt_change = core_gh.page_entries, core_gh.prompt_change
list_is_complete, prompt_scan, one_object = core_gh.list_is_complete, core_gh.prompt_scan, core_gh.one_object
core_gh._tree_diff = lambda fetch, repo, base, head: tree_diff(fetch, repo, base, head)


def tree_entries(tree, prefix=""):
    """Every non-directory path of one tree response mapped to its entry, or None.

    A blob is a file and a `commit` entry is a submodule: both can carry
    prompt text, so both are kept. Only the directory entries are dropped,
    because a directory is not a changed path of its own. The whole entry is
    kept (type, mode and sha) and not just the sha: a mode-only change keeps
    the blob sha while changing what git records, and a submodule has no blob
    sha at all. A tree GitHub truncated, or an entry without a usable path,
    is not a complete picture of the paths, so it is None.
    """
    tree = one_object(tree)
    if not isinstance(tree, dict) or tree.get("truncated"):
        return None
    entries = tree.get("tree")
    if not isinstance(entries, list):
        return None
    paths = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") == "tree":
            continue
        path = entry.get("path")
        if not isinstance(path, str) or not path:
            # An entry GitHub gave no path for is a tree that cannot be read
            # completely, so it decides nothing.
            return None
        paths[prefix + path] = (entry.get("type"), entry.get("mode"), entry.get("sha"))
    return paths


# A recursive tree listing stops at 100,000 entries or 7 MB, so a big
# repository arrives truncated. Its directories are then read in step, and
# a directory whose subtree sha is the same on both sides is skipped without
# a request, so a code-only change spends the budget on the directories it
# touched rather than on every directory of the repository. The bound is
# still finite: a walk that cannot finish is unknown, never clear.
TREE_REQUESTS = 5000


def tree_paths(fetch, repo, ref, requests=None):
    """Every non-directory path of one commit's tree, or None.

    `fetch(endpoint)` is a reader's own `gh api` read. The recursive listing
    is the cheap read. A truncated one is no list of paths at all: the walk
    starts again from a fresh, non-recursive root listing, so the files at
    the root count as well, and reads each directory in turn. That is how a
    repository too big for one listing still yields every path instead of
    blocking the pull request for ever.
    """
    budget = [TREE_REQUESTS] if requests is None else requests
    budget[0] -= 1
    if budget[0] < 0:
        return None
    root = fetch(f"repos/{repo}/git/trees/{ref}?recursive=1")
    complete = tree_entries(root)
    if complete is not None:
        return complete
    tree = one_object(root)
    if not isinstance(tree, dict) or not tree.get("truncated"):
        return None
    paths = {}
    stack = [(ref, "")]
    while stack:
        sha, prefix = stack.pop()
        if not isinstance(sha, str) or not sha:
            return None
        budget[0] -= 1
        if budget[0] < 0:
            return None
        directory = one_object(fetch(f"repos/{repo}/git/trees/{sha}"))
        if not isinstance(directory, dict) or directory.get("truncated"):
            return None
        entries = directory.get("tree")
        if not isinstance(entries, list):
            return None
        for entry in entries:
            if not isinstance(entry, dict):
                return None
            path = entry.get("path")
            if not isinstance(path, str) or not path:
                return None
            if entry.get("type") == "tree":
                if not isinstance(entry.get("sha"), str) or not entry["sha"]:
                    return None
                stack.append((entry["sha"], f"{prefix}{path}/"))
                continue
            paths[prefix + path] = (entry.get("type"), entry.get("mode"), entry.get("sha"))
    return paths


def parse_listing(listing):
    """One tree listing as `(files, directories)`, or None when it is not whole.

    A blob is a file and a `commit` entry is a submodule: both can carry
    prompt text, so both are kept. A directory is not a changed path of its
    own, so it is kept apart with its subtree sha: two sides of a walk that
    hold the same sha hold the same paths, and neither needs reading.
    """
    listing = one_object(listing)
    if not isinstance(listing, dict) or listing.get("truncated"):
        return None
    entries = listing.get("tree")
    if not isinstance(entries, list):
        return None
    files, directories = {}, {}
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        path = entry.get("path")
        if not isinstance(path, str) or not path:
            return None
        if entry.get("type") == "tree":
            sha = entry.get("sha")
            if not isinstance(sha, str) or not sha:
                return None
            directories[path] = sha
            continue
        files[path] = (entry.get("type"), entry.get("mode"), entry.get("sha"))
    return files, directories


def read_listing(fetch, repo, ref, budget, recursive=False):
    """One tree listing read as `(files, directories)`, or None.

    None means the budget is spent or the read is not a whole listing, so a
    caller never reads it as an empty tree.
    """
    budget[0] -= 1
    if budget[0] < 0:
        return None
    query = "?recursive=1" if recursive else ""
    return parse_listing(fetch(f"repos/{repo}/git/trees/{ref}{query}"))


def walked_changes(fetch, repo, before, base, after, head, budget):
    """The changed paths of two trees, reading only the directories that differ.

    A repository too big for one recursive listing is read directory by
    directory, both sides in step. A directory whose subtree sha is the same
    on both sides holds the same paths, so it is skipped without spending a
    request: a code-only change pays for the directories it touched, not for
    every directory of the repository. A side that already has a whole
    listing contributes its root entries, so its root is not read again.
    """
    def root(side, ref):
        if side is None:
            return read_listing(fetch, repo, ref, budget)
        files, directories = side
        return ({path: entry for path, entry in files.items() if "/" not in path},
                {path: sha for path, sha in directories.items() if "/" not in path})

    before_root, after_root = root(before, base), root(after, head)
    if before_root is None or after_root is None:
        return None
    changed = set()
    stack = [(before_root, after_root, "")]
    while stack:
        (before_files, before_dirs), (after_files, after_dirs), prefix = stack.pop()
        for name, entry in after_files.items():
            if before_files.get(name) != entry:
                changed.add(prefix + name)
        for name in before_files:
            if name not in after_files:
                changed.add(prefix + name)
        for name in set(before_dirs) | set(after_dirs):
            before_sha, after_sha = before_dirs.get(name), after_dirs.get(name)
            if before_sha is not None and before_sha == after_sha:
                continue
            sides = []
            for sha in (before_sha, after_sha):
                side = ({}, {}) if sha is None else read_listing(fetch, repo, sha, budget)
                if side is None:
                    return None
                sides.append(side)
            stack.append((sides[0], sides[1], f"{prefix}{name}/"))
    return sorted(changed)


def changed_paths(before, after):
    """The paths whose entry differs between two commit trees.

    An entry is its type, mode and sha, so a renamed, retyped, re-moded or
    rewritten path is changed. A path only on one side is changed too.
    """
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    changed = {path for path, sha in after.items() if before.get(path) != sha}
    changed.update(path for path in before if path not in after)
    return sorted(changed)


def tree_diff(fetch, repo, base, head, requests=None):
    """The complete changed paths of a pull request, or None.

    `fetch(endpoint)` is a reader's own `gh api` read. The files endpoint
    stops at 3,000 entries, so a bigger pull request's list is incomplete by
    construction and can never be cleared; comparing the merge base's tree
    with the head's tree gives every changed path instead, which is what the
    hold decides on. Both refs are the ones the caller pinned, so a head that
    moves during the gate cannot change the answer. A repository too big for
    one recursive listing is walked with its unchanged directories skipped,
    so the walk budgets for the changed paths and not for the whole tree.
    None means the diff could not be read completely.
    """
    budget = [TREE_REQUESTS] if requests is None else requests
    compare = one_object(fetch(f"repos/{repo}/compare/{base}...{head}"))
    merge_base = ((compare or {}).get("merge_base_commit") or {}).get("sha")
    if not isinstance(merge_base, str) or not merge_base:
        return None
    before = read_listing(fetch, repo, merge_base, budget, recursive=True)
    after = read_listing(fetch, repo, head, budget, recursive=True)
    if before is not None and after is not None:
        return changed_paths(before[0], after[0])
    return walked_changes(fetch, repo, before, merge_base, after, head, budget)
