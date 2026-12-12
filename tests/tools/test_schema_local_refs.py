"""Local references in model-facing tool schemas resolve after sanitization."""

from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from tools.schema_sanitizer import sanitize_tool_schemas


def _local_refs(resource):
    node = resource.contents
    if not isinstance(node, dict):
        return
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#"):
        yield ref
    for child in resource.subresources():
        yield from _local_refs(child)
    # Draft 7 also allows schema dependencies alongside lists of names.
    for dependency in node.get("dependencies", {}).values():
        if isinstance(dependency, dict):
            yield from _local_refs(DRAFT202012.create_resource(dependency))


def test_sanitized_tool_schema_has_no_dangling_local_refs():
    parameters = {
        "$defs": {"unit": {"type": "string"}},
        "properties": {
            "amount": {"$ref": "#/anyOf/0/properties/value"},
            "unit": {"$ref": "#/$defs/unit", "examples": [{"$ref": "#/literal"}]},
            "quantity": {"$ref": "#/allOf/0", "required": ["unit"]},
            "other": {"$ref": "#/not/properties/other"},
        },
        "dependencies": {"amount": {"$ref": "#/anyOf/1"}, "unit": ["amount"]},
        "not": {"properties": {"other": {"type": "boolean"}}},
        "allOf": [{"required": ["amount"]}],
        "anyOf": [
            {"properties": {"value": {"type": "integer"}}},
            {"properties": {"label": {"type": "string"}}},
        ],
    }
    tool = {"type": "function", "function": {"name": "measure", "parameters": parameters}}

    sanitized = sanitize_tool_schemas([tool])[0]["function"]["parameters"]

    resource = DRAFT202012.create_resource(sanitized)
    resolver = Registry().resolver_with_root(resource)
    refs = set(_local_refs(resource))
    assert "#/$defs/unit" in refs
    for ref in sorted(refs):
        resolver.lookup(ref)
    assert sanitized["dependencies"]["unit"] == ["amount"]
    assert sanitized["properties"]["unit"]["examples"] == [{"$ref": "#/literal"}]

    validate = Draft202012Validator(sanitized["properties"]["quantity"]).is_valid
    assert validate({"amount": 1, "unit": "m"})
    assert not validate({"amount": 1})
    assert not validate({"unit": "m"})
