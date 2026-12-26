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


def native_transport_unsupported(stderr):
    """True when an HTTP provider rejected native tool-calling itself."""
    status, detail = status_detail(stderr)
    if status not in {"400", "404", "422", "501"}:
        return False
    return bool(re.search(r"\b(?:tools?|functions?|parallel_tool_calls|tool_choice|tool_calls?|function_call)\b",
                          detail, re.IGNORECASE))


def native_empty_note(events):
    """User/model-facing note for an empty native-tool reply."""
    finish = ""
    if events and isinstance(events[-1], dict):
        finish = str(events[-1].get("done_reason") or "")
    if finish == "tool_calls":
        return ("The provider ended the reply as a tool call but sent no tool-call payload. "
                "Continue with JSON actions exactly as instructed.")
    return "Native function calling returned no usable action. Continue with JSON actions exactly as instructed."


def native_failure_note(events):
    """Model-facing correction for a native tool transport failure."""
    kind = ""
    if events and isinstance(events[-1], dict):
        kind = str(events[-1].get("native_error") or "")
    if kind in ("malformed-tool-arguments", "non-object-tool-arguments"):
        return ("The provider sent malformed tool-call arguments. "
                "Continue with JSON actions exactly as instructed.")
    if kind == "unknown-tool":
        return ("The provider called a tool that is not available. "
                "Continue with JSON actions exactly as instructed.")
    return native_empty_note(events)


def native_failure_summary(events):
    """Short user-facing activity summary for a native transport failure."""
    kind = ""
    if events and isinstance(events[-1], dict):
        kind = str(events[-1].get("native_error") or "")
    if kind in ("malformed-tool-arguments", "non-object-tool-arguments"):
        return "Provider sent malformed tool arguments; using JSON actions"
    if kind == "unknown-tool":
        return "Provider called an unknown tool; using JSON actions"
    if events and isinstance(events[-1], dict) and events[-1].get("done_reason") == "tool_calls":
        return "Provider sent no tool payload; using JSON actions"
    return "Native calling returned no action; using JSON actions"
