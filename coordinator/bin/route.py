import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import models


def refusal_response(failure, now):
    try:
        reply = json.loads(failure) if isinstance(failure, str) else failure
    except ValueError:
        return {"error": failure}, None, None
    if isinstance(reply, str):
        return {"error": reply}, None, None
    if not isinstance(reply, dict):
        return {}, None, None
    payload = reply if "error" in reply else {"error": reply}
    error = reply.get("error")
    parts = (reply, error if isinstance(error, dict) else {})
    codes = [str(part.get(key)) for part in parts for key in ("statusCode", "status", "code")]
    status = next((int(code) for code in codes if re.fullmatch(r"[1-5][0-9]{2}", code)), None)
    if status != 429:
        return payload, status, None
    headers = reply.get("headers") or (error.get("headers") if isinstance(error, dict) else None)
    if not isinstance(headers, dict):
        return payload, status, None
    headers = {key.lower(): value for key, value in headers.items() if isinstance(key, str)}
    retry = headers.get("retry-after")
    if isinstance(retry, str) and "," in retry:
        try:
            stamp = parsedate_to_datetime(retry)
            retry = stamp.timestamp() - now if stamp.tzinfo is not None else None
        except (ValueError, OverflowError, OSError):
            retry = None
    for value, offset in ((retry, now), (headers.get("x-ratelimit-reset"), 0)):
        if isinstance(value, bool):
            continue
        try:
            reset = offset + float(value)
            datetime.fromtimestamp(reset, timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if reset > now:
            return payload, status, reset
    return payload, status, None


def on_refusal(selection, task_type, list_name, *, active_counts, allow):
    refused = models.selection_identities(selection, list_name)
    return models.first_available(list_name, task_type=task_type, active_counts=active_counts,
                                  blocked=models.blocked_identities(table=None) | refused, allow=allow)
