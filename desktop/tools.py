"""Generic tool interface and central dispatch shared between tutor and organizer.

No memory imports: tools are registered with closures by their owners. The
registry enforces role/availability on every dispatch, blocks direct
calls to approval-required tools, performs no implicit retries and sanitizes
errors so provider details, credentials or internals never leak to the model.
"""
import json
from dataclasses import dataclass


class ToolError(Exception):
    """A tool failure whose message is already safe to show the model."""

_SIMPLE_TYPES = {"string", "integer", "number", "boolean", "null"}
_MAX_DEPTH = 4


def _valid_schema(schema, depth=0):
    """Supported JSON-schema subset only; anything else fails closed."""
    if depth > _MAX_DEPTH or not isinstance(schema, dict):
        return False
    kind = schema.get("type")
    if kind not in _SIMPLE_TYPES | {"array", "object"}:
        return False
    allowed = {"type", "description", "properties", "required", "items", "enum",
               "minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum",
               "additionalProperties"}
    if not set(schema.keys()) <= allowed:
        return False
    if "required" in schema:
        if not isinstance(schema["required"], list) or not all(isinstance(r, str) for r in schema["required"]):
            return False
    if "enum" in schema:
        if not isinstance(schema["enum"], list) or not all(isinstance(e, (str, int, float, bool)) for e in schema["enum"]):
            return False
    for bound in ("minItems", "maxItems", "minLength", "maxLength"):
        if bound in schema and (not isinstance(schema[bound], int) or isinstance(schema[bound], bool) or schema[bound] < 0):
            return False
    for bound in ("minimum", "maximum"):
        if bound in schema and (not isinstance(schema[bound], (int, float)) or isinstance(schema[bound], bool)
                                or schema[bound] != schema[bound] or schema[bound] in (float("inf"), float("-inf"))):
            return False
    pairs = (("minItems", "maxItems"), ("minLength", "maxLength"), ("minimum", "maximum"))
    for low, high in pairs:
        if low in schema and high in schema and schema[low] > schema[high]:
            return False
    if kind == "object":
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            return False
        for sub in properties.values():
            if not _valid_schema(sub, depth + 1):
                return False
    if kind == "array":
        items = schema.get("items")
        if items is not None and not _valid_schema(items, depth + 1):
            return False
    return True


def _check_value(schema, value, path):
    """Recursive validation of one value against the supported schema subset.
    Objects with explicit properties are closed; a bare {type: object} is an
    unconstrained domain object the tool itself must validate."""
    types = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
             "array": list, "object": dict, "null": type(None)}
    kind = schema.get("type")
    expected = types.get(kind)
    if expected is not None and not isinstance(value, expected):
        return "wrong type for argument: " + path
    if isinstance(value, bool) and kind in ("integer", "number"):
        return "wrong type for argument: " + path
    if kind == "integer" and isinstance(value, float):
        return "wrong type for argument: " + path
    if "enum" in schema and value not in schema["enum"]:
        return "argument not in allowed values: " + path
    if kind == "string":
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return "argument too long: " + path
        if "minLength" in schema and len(value) < schema["minLength"]:
            return "argument too short: " + path
    if kind in ("integer", "number") and not isinstance(value, bool):
        if value != value or value in (float("inf"), float("-inf")):
            return "nonfinite number in argument: " + path
        if "maximum" in schema and value > schema["maximum"]:
            return "argument too large: " + path
        if "minimum" in schema and value < schema["minimum"]:
            return "argument too small: " + path
    if kind == "array":
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return "too many items in argument: " + path
        if "minItems" in schema and len(value) < schema["minItems"]:
            return "too few items in argument: " + path
        items = schema.get("items")
        if isinstance(items, dict):
            for index, element in enumerate(value):
                problem = _check_value(items, element, path + "[%d]" % index)
                if problem:
                    return problem
    if kind == "object" and "properties" in schema:
        properties = schema["properties"]
        for key in value:
            if key not in properties:
                return "unknown argument: " + path + "." + key
        for key in schema.get("required", []):
            if key not in value:
                return "missing argument: " + path + "." + key
        for key, element in value.items():
            problem = _check_value(properties[key], element, path + "." + key)
            if problem:
                return problem
    return ""


def _check_arguments(schema, arguments):
    """Validate arguments against the supported subset. Returns an error string or ''."""
    if not isinstance(arguments, dict):
        return "arguments must be an object"
    return _check_value(schema, arguments, "arguments") or ""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict
    roles: frozenset
    effect: str  # read, stage, write
    approval: bool
    retryable: bool
    result_type: str
    available: object  # Callable[[context], bool]
    execute: object    # Callable[[arguments, context], structured result]


class ToolRegistry:
    def __init__(self, tools):
        self._tools = {}
        for tool in tools:
            if not isinstance(tool, Tool) or not tool.name or tool.name in self._tools:
                raise ValueError("invalid or duplicate tool")
            if not _valid_schema(tool.input_schema) or tool.input_schema.get("type") != "object":
                raise ValueError("unsupported tool schema: " + tool.name)
            if tool.effect not in ("read", "stage", "write"):
                raise ValueError("unknown tool effect: " + tool.name)
            if not callable(tool.available) or not callable(tool.execute):
                raise ValueError("tool requires available/execute callables: " + tool.name)
            self._tools[tool.name] = tool

    def names(self):
        return sorted(self._tools)

    def describe(self, role, context=None):
        """Active tool definitions for this role only. Anything that raises or
        is unavailable is simply omitted from the listing."""
        out = []
        for tool in sorted(self._tools.values(), key=lambda t: t.name):
            if role not in tool.roles:
                continue
            try:
                if not tool.available(context):
                    continue
            except Exception:
                continue
            out.append({
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.input_schema,
                "effect": tool.effect,
                "approval": tool.approval,
            })
        return out

    def call(self, name, arguments, role, context=None, *, approved=False):
        """Dispatch one call with full enforcement. Returns (ok, result_or_error).
        Approval-required tools run only through the explicit approved=True path
        (the UI after user confirmation) — never through model dispatch, and the
        model can never supply approval."""
        tool = self._tools.get(name)
        if tool is None:
            return False, "unknown tool"
        if role not in tool.roles:
            return False, "tool not available for this role"
        try:
            if not tool.available(context):
                return False, "tool not currently available"
        except Exception:
            return False, "tool not currently available"
        if tool.approval and not approved:
            return False, "tool requires user approval"
        problem = _check_arguments(tool.input_schema, arguments)
        if problem:
            return False, problem
        try:
            result = tool.execute(arguments, context)
        except ToolError as err:
            return False, str(err)
        except Exception:
            # sanitized: never forward exception details, which can carry internals
            return False, "tool execution failed"
        if tool.result_type == "text":
            return True, str(result if result is not None else "")
        try:
            json.dumps(result)
        except (TypeError, ValueError):
            return False, "tool returned a non-JSON result"
        return True, result
