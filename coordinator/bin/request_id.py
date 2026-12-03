from typing import NamedTuple, Optional

import journal


class Id(NamedTuple):
    kind: str
    repo: Optional[str] = None
    pr: Optional[int] = None
    head: Optional[str] = None
    ticket: Optional[int] = None
    attempt: Optional[int] = None
    suffix: Optional[str] = None


def gate(repo: str, pr: int, head: str) -> str:
    return f"gate:{repo}#{pr}:{head}"


def ticket(repo: str, n: int, attempt: int) -> str:
    return f"ticket:{repo}#{n}:a{attempt}"


def parse(cid: object) -> Id:
    if not isinstance(cid, str) or "\n" in cid:
        return Id("other")
    prefix, _, body = cid.partition(":")
    if prefix.lower() == "gate":
        ref, _, tail = body.partition(":")
        head, separator, suffix = tail.partition(":")
        fields = journal.parse_request_id(f"gate:{ref}:{head.lower()}")
        if fields["kind"] == "gate":
            return Id("gate", fields["repo"], fields["pr"], fields["head"],
                      suffix=suffix if separator else None)
        return Id("other")
    fields = journal.parse_request_id(cid)
    return Id(kind=fields["kind"], repo=fields["repo"], pr=fields["pr"], head=fields["head"],
              ticket=fields["ticket"], attempt=fields["attempt"], suffix=fields["data"].get("suffix"))
