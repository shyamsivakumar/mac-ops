if __package__:
    from . import gh_gateway
    from . import inbox as _inbox
else:
    import gh_gateway
    import inbox as _inbox

inbox = _inbox

LIMIT = _inbox.POLL_LIMIT
FIELDS = _inbox.POLL_FIELDS
HUMAN_LABEL = _inbox.POLL_HUMAN_LABEL
CI_CONTEXTS = _inbox.POLL_CI_CONTEXTS


def configured_repos():
    return _inbox.poll_configured_repos()


def fetch(repo):
    return _inbox.poll_fetch(repo, gh_gateway.run, gh_gateway.floor, limit=LIMIT, fields=FIELDS)


def _int(value):
    return _inbox._poll_int(value)


def _valid(pr):
    return _inbox._poll_valid(pr, int_fn=_int)


def poll_prs(repos, fetch, *, now):
    return _inbox.poll_prs(repos, fetch, now=now, budget_error=gh_gateway.ApiBudgetExhausted, valid_fn=_valid, poll_pr_fn=_poll_pr)


def ci_contexts():
    return _inbox.poll_ci_contexts(default=CI_CONTEXTS)


def fetch_status(repo):
    return _inbox.poll_fetch_status(repo, gh_gateway.run, gh_gateway.floor)


def poll_ci(repos, fetch_status, *, now):
    return _inbox.poll_ci(repos, fetch_status, now=now, budget_error=gh_gateway.ApiBudgetExhausted, int_fn=_int, contexts_fn=ci_contexts, txn_fn=inbox.txn, insert_fn=inbox._insert)


def _mark(conn, key, ts):
    return _inbox._poll_mark(conn, key, ts)


def _epoch(stamp):
    return _inbox._poll_epoch(stamp)


def _poll_pr(repo, pr, now):
    return _inbox._poll_pr(repo, pr, now, txn_fn=inbox.txn, insert_fn=inbox._insert, mark_fn=_mark, epoch_fn=_epoch, human_label=HUMAN_LABEL)
