from __future__ import annotations

if __package__:
    from . import core_store
else:
    import core_store

PR_REF_WORDS = core_store.PR_REF_WORDS
PR_REF_WORD = core_store.PR_REF_WORD
PR_REF_NUMBER = core_store.PR_REF_NUMBER
PR_REF_OPEN = core_store.PR_REF_OPEN
PR_REF_SEPARATOR = core_store.PR_REF_SEPARATOR
FENCED_BLOCK = core_store.FENCED_BLOCK

same_repo = core_store.same_repo
reference_numbers = core_store.reference_numbers
line_references = core_store.line_references
references_issue = core_store.references_issue
pr_ticket_refs = core_store.pr_ticket_refs

__all__ = [
    "FENCED_BLOCK",
    "PR_REF_NUMBER",
    "PR_REF_OPEN",
    "PR_REF_SEPARATOR",
    "PR_REF_WORD",
    "PR_REF_WORDS",
    "line_references",
    "pr_ticket_refs",
    "reference_numbers",
    "references_issue",
    "same_repo",
]
