from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import inbox as _inbox
elif __package__:
    from . import inbox as _inbox
else:
    import inbox as _inbox

inbox = _inbox

NOTICE_PREFIX = _inbox.NOTICE_PREFIX
OWN_NOTICE = _inbox.OWN_NOTICE
CLOSED_NOTICE = _inbox.CLOSED_NOTICE
KINDS = _inbox.OUTBOX_KINDS
REISSUE_AFTER = _inbox.REISSUE_AFTER


def shadow_on():
    return _inbox.outbox_shadow_on()


def _insert(conn, run_id, index, kind, target, body, reason, now):
    return _inbox._outbox_insert(conn, run_id, index, kind, target, body, reason, now, kinds=KINDS, notice_prefix=NOTICE_PREFIX)


def add(run_id, index, kind, target, body, *, reason=None, now):
    return _inbox.outbox_add(run_id, index, kind, target, body, reason=reason, now=now, txn_fn=inbox.txn, insert_fn=_insert)


def _claim(skip, clock, lease):
    return _inbox._outbox_claim(skip, clock, lease, txn_fn=inbox.txn, closed_notice=CLOSED_NOTICE)


def drain(sender, *, now, shadow=None, lease=600, limit=50, clock=None):
    return _inbox.outbox_drain(sender, now=now, shadow=shadow, lease=lease, limit=limit, clock=clock, txn_fn=inbox.txn, shadow_fn=shadow_on, claim_fn=_claim, closed_notice=CLOSED_NOTICE)


def reap(*, now):
    return _inbox.outbox_reap(now=now, txn_fn=inbox.txn)


def _notice_key(repo, pr, head, action, again=False):
    return _inbox._outbox_notice_key(repo, pr, head, action, again, notice_prefix=NOTICE_PREFIX)


def _insert_notice(conn, run_id, repo, pr, head, action, ts, again):
    return _inbox._outbox_insert_notice(conn, run_id, repo, pr, head, action, ts, again, notice_key_fn=_notice_key)


def request_notice(run_id, index, repo, pr, head, action, *, now):
    return _inbox.outbox_request_notice(run_id, index, repo, pr, head, action, now=now, txn_fn=inbox.txn, insert_notice_fn=_insert_notice)


def close_requests(*, now):
    return _inbox.outbox_close_requests(now=now, txn_fn=inbox.txn, own_notice=OWN_NOTICE)


def reissue_due(*, now):
    return _inbox.outbox_reissue_due(now=now, txn_fn=inbox.txn, own_notice=OWN_NOTICE, reissue_after=REISSUE_AFTER, insert_notice_fn=_insert_notice)
