"""Synthetic, bounded tools over a fixed fictional dataset.

Every tool is a pure function over in-memory data. Arguments are validated against the
declared schema before use; unknown tools, invalid arguments and oversized results are
reported as errors and never executed. No shell, filesystem, network or ``eval``.
"""

import json

from jsonschema import Draft202012Validator

# Fictional, deterministic records. They describe no real person, system or event.
RECORDS = {
    f"rec-{n:03d}": {
        "id": f"rec-{n:03d}",
        "site": ("alpha", "beta", "gamma", "delta")[n % 4],
        "category": ("inventory", "maintenance", "audit")[n % 3],
        "value": (n * 37) % 101,
    }
    for n in range(1, 33)
}
EVENTS = tuple(
    {"event_id": f"evt-{n:03d}", "record_id": f"rec-{(n % 32) + 1:03d}", "kind": kind}
    for n, kind in enumerate(("created", "checked", "moved", "closed") * 8, start=1)
)

SCHEMAS = {
    "lookup_record": {
        "type": "object",
        "properties": {"record_id": {"type": "string", "pattern": "^rec-[0-9]{3}$"}},
        "required": ["record_id"],
        "additionalProperties": False,
    },
    "search_events": {
        "type": "object",
        "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 32}},
        "required": ["query"],
        "additionalProperties": False,
    },
    "compare_records": {
        "type": "object",
        "properties": {
            "first_id": {"type": "string", "pattern": "^rec-[0-9]{3}$"},
            "second_id": {"type": "string", "pattern": "^rec-[0-9]{3}$"},
        },
        "required": ["first_id", "second_id"],
        "additionalProperties": False,
    },
    "calculate_summary": {
        "type": "object",
        "properties": {
            "record_ids": {
                "type": "array",
                "items": {"type": "string", "pattern": "^rec-[0-9]{3}$"},
                "minItems": 1,
                "maxItems": 8,
            }
        },
        "required": ["record_ids"],
        "additionalProperties": False,
    },
}
DESCRIPTIONS = {
    "lookup_record": "Return one fictional record by identifier.",
    "search_events": "Return fictional events whose kind or record matches the query.",
    "compare_records": "Compare the values of two fictional records.",
    "calculate_summary": "Return count, total and mean value of fictional records.",
}
# Gateway tool definitions reject the "pattern" keyword in response schemas only;
# function parameter schemas keep it (bounded validator; no reference resolution).


def definitions(names=None):
    """OpenAI-compatible function definitions for the requested tools."""
    names = names or tuple(SCHEMAS)
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": DESCRIPTIONS[name],
                "parameters": SCHEMAS[name],
            },
        }
        for name in names
    ]


class ToolError(Exception):
    """A refused tool call. ``code`` is a fixed identifier; arguments are never echoed."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _lookup_record(record_id):
    if record_id not in RECORDS:
        raise ToolError("unknown_record")
    return RECORDS[record_id]


def _search_events(query):
    found = [e for e in EVENTS if query in (e["kind"], e["record_id"])]
    return {"query": query, "matches": found[:8], "truncated": len(found) > 8}


def _compare_records(first_id, second_id):
    first, second = _lookup_record(first_id), _lookup_record(second_id)
    return {
        "first_id": first_id,
        "second_id": second_id,
        "difference": first["value"] - second["value"],
        "same_site": first["site"] == second["site"],
    }


def _calculate_summary(record_ids):
    values = [_lookup_record(record_id)["value"] for record_id in record_ids]
    return {"count": len(values), "total": sum(values), "mean": round(sum(values) / len(values), 2)}


_IMPLEMENTATIONS = {
    "lookup_record": _lookup_record,
    "search_events": _search_events,
    "compare_records": _compare_records,
    "calculate_summary": _calculate_summary,
}
_VALIDATORS = {name: Draft202012Validator(schema) for name, schema in SCHEMAS.items()}


class Toolbox:
    """Executes only the allowlisted synthetic tools, with a bounded result size."""

    def __init__(self, names=None, *, max_result_bytes=4096, padding=0):
        self.names = tuple(names or SCHEMAS)
        if not set(self.names) <= set(_IMPLEMENTATIONS):
            raise ValueError("unknown synthetic tool")
        self.max_result_bytes = max_result_bytes
        # Deterministic filler, used only to grow tool results in context-growth scenarios.
        self.padding = padding
        self.executed = []

    def definitions(self):
        return definitions(self.names)

    def execute(self, name, arguments):
        """Return the JSON text of the result; raise ``ToolError`` without executing."""
        if name not in self.names:
            raise ToolError("unknown_tool")
        if not isinstance(arguments, str) or len(arguments.encode()) > 2048:
            raise ToolError("invalid_arguments")
        try:
            parsed = json.loads(arguments, parse_constant=_reject)
        except (ValueError, RecursionError):
            raise ToolError("invalid_arguments") from None
        if not isinstance(parsed, dict) or not _VALIDATORS[name].is_valid(parsed):
            raise ToolError("invalid_arguments")
        result = _IMPLEMENTATIONS[name](**parsed)
        if self.padding:
            result = {**result, "padding": "p" * self.padding}
        text = json.dumps(result, separators=(",", ":"), sort_keys=True)
        if len(text.encode()) > self.max_result_bytes:
            raise ToolError("result_too_large")
        self.executed.append(name)
        return text


def _reject(_):
    raise ValueError("non-finite number")
