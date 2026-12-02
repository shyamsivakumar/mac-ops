import json
import math

import models


def header_reset(failure, now):
    try:
        reply = json.loads(failure) if isinstance(failure, str) else failure
    except ValueError:
        return None
    if not isinstance(reply, dict):
        return None
    error = reply.get("error")
    if not any(str(container.get(key)) == "429"
               for container in (reply, error if isinstance(error, dict) else {})
               for key in ("status", "statusCode", "code")):
        return None
    headers = reply.get("headers") or (error.get("headers") if isinstance(error, dict) else None)
    if not isinstance(headers, dict):
        return None
    headers = {key.lower(): value for key, value in headers.items() if isinstance(key, str)}
    for name, offset in (("retry-after", now), ("x-ratelimit-reset", 0)):
        value = headers.get(name)
        if isinstance(value, bool):
            continue
        try:
            reset = offset + float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(reset) and reset > now:
            return reset
    return None


def on_refusal(selection, task_type, list_name, *, active_counts, allow):
    refused = models.selection_identities(selection, list_name)
    return models.first_available(list_name, task_type=task_type, active_counts=active_counts,
                                  blocked=models.blocked_identities(table=None) | refused, allow=allow)
