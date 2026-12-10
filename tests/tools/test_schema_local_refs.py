"""Local references in model-facing tool schemas resolve after sanitization."""

from referencing import Registry
from referencing.jsonschema import DRAFT202012

from tools.schema_sanitizer import sanitize_tool_schemas


def _local_refs(node):
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#"):
            yield ref
        for child in node.values():
            yield from _local_refs(child)
    elif isinstance(node, list):
        for child in node:
            yield from _local_refs(child)


def test_sanitized_tool_schema_has_no_dangling_local_refs():
    parameters = {
        "$defs": {"unit": {"type": "string"}},
        "properties": {
            "amount": {"$ref": "#/anyOf/0/properties/value"},
            "unit": {"$ref": "#/$defs/unit"},
        },
        "anyOf": [
            {"properties": {"value": {"type": "integer"}}},
            {"properties": {"label": {"type": "string"}}},
        ],
    }
    tool = {"type": "function", "function": {"name": "measure", "parameters": parameters}}

    sanitized = sanitize_tool_schemas([tool])[0]["function"]["parameters"]

    resolver = Registry().resolver_with_root(DRAFT202012.create_resource(sanitized))
    refs = set(_local_refs(sanitized))
    assert refs  # Exercise the invariant on a schema that still contains references.
    for ref in sorted(refs):
        resolver.lookup(ref)
