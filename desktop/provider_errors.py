import re

_STATUS = re.compile(
    r"(?:cloud provider returned\s+)?http(?:\s+status)?:?\s*(\d{3})(?::\s*([^\n]+))?",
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


def native_transport_unsupported(stderr):
    """True when an HTTP provider rejected native tool-calling itself."""
    text = (stderr or "").lower()
    if "http" not in text or not any(code in text for code in ("400", "404", "422", "501")):
        return False
    return any(word in text for word in ("tool", "function", "parallel_tool_calls", "tool_choice"))
