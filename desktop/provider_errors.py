import re

_STATUS = re.compile(
    r"(?:cloud provider returned\s+)?http(?:\s+status)?:?\s*(\d{3})(?:\s+[A-Za-z][A-Za-z ]*)?(?::\s*([^\n]+))?",
    re.IGNORECASE,
)


def status_detail(error):
    """Extract an HTTP status and the provider's own short structured detail."""
    match = _STATUS.search(error or "")
    if not match:
        return "", ""
    detail = (match.group(2) or "").strip()
    return match.group(1), detail[:180]


def append_detail(message, detail):
    """Append provider detail as one readable sentence."""
    if not detail:
        return message
    return message.rstrip(".") + ": " + detail.rstrip(".") + "."


def sanitize(error, cloud):
    """User-facing provider failure text; never forwards raw worker internals."""
    low = error.lower()
    status, detail = status_detail(error)
    if status:
        return append_detail("The provider returned HTTP " + status + ".", detail if cloud else "")
    if "connection refused" in low or "failed to connect" in low:
        return "Could not reach the provider."
    if "timed out" in low or "timeout" in low:
        return "The provider did not respond in time."
    if "context" in low and "limit" in low:
        return "Context limit reached."
    return "The cloud provider request failed." if cloud else "The provider request failed."
