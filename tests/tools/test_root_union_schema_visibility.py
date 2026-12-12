import copy
import json
from pathlib import Path
from types import SimpleNamespace

from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from tools import arg_coercion, calls, schemas
from tools.mcp.schema import _convert_mcp_schema
from tools.registry import ToolRegistry
from tools.schema_sanitizer import sanitize_tool_schemas


def test_whoop_fields_survive_cached_definitions_and_dispatch(monkeypatch):
    raw = json.loads((Path(__file__).parent / "fixtures/whoop_feedback_input_schema.json").read_text())
    original = copy.deepcopy(raw)
    converted = _convert_mcp_schema("whoop-journal", SimpleNamespace(
        name="whoop_feedback", description="Submit feedback.", inputSchema=raw,
    ))
    registered = copy.deepcopy(converted)
    validator = Draft202012Validator(raw)
    received = []

    def submit(args):
        validator.validate(args)
        received.append(args)
        return '{"accepted":true}'

    registry = ToolRegistry()
    name = converted["name"]
    registry.register(name=name, toolset="whoop-test", schema=converted, handler=submit)
    for module in (schemas, calls, arg_coercion):
        monkeypatch.setattr(module, "registry", registry)
    monkeypatch.setattr(schemas, "_select_tool_names", lambda *args: [name])
    schemas._clear_tool_defs_cache()
    try:
        options = dict(quiet_mode=True, skip_tool_search_assembly=True)
        first = schemas.get_tool_definitions(**options)[0]
        assert schemas.get_tool_definitions(**options)[0] is first
        exposed = first["function"]["parameters"]
        assert exposed["properties"] == {
            name: fragment for arm in raw["anyOf"] for name, fragment in arm["properties"].items()
        }
        assert exposed["required"] == []
        assert "anyOf" not in exposed
        for args in ({"title": "Bug", "description": "Details"},
                     {"confirm": True, "draft_id": "12345678-1234-1234-1234-123456789abc"}):
            result = calls.handle_function_call(
                name, args, skip_pre_tool_call_hook=True, skip_tool_request_middleware=True,
                skip_tool_execution_middleware=True,
            )
            assert json.loads(result) == {"accepted": True}
        assert received == [{"title": "Bug", "description": "Details"},
                            {"confirm": True, "draft_id": "12345678-1234-1234-1234-123456789abc"}]
        assert raw == original
        assert registry.get_schema(name) == registered
    finally:
        schemas._clear_tool_defs_cache()


def test_root_union_preserves_owned_names_shared_requirements_and_local_refs(monkeypatch):
    raw = {
        "type": "object",
        "properties": {
            "wire_key": {"type": "string"},
            "alias": {"$ref": "#/oneOf/0/properties/wire%20key"},
        },
        "required": ["wire_key"],
        "oneOf": [
            {"properties": {
                "wire key": {"type": "integer"},
                "common flag": {"type": "boolean"},
                "guess": {"anyOf": [
                    {"properties": {"a b": {"type": "string"}}},
                    {"properties": {"a@b": {"type": "string"}}},
                ]},
            }, "required": ["wire key", "common flag"]},
            {"$ref": "#/$defs/second"},
        ],
        "$defs": {"second": {
            "properties": {"mode": {"const": "other"}, "common flag": {"type": "boolean"}},
            "required": ["mode", "common flag"],
        }},
    }
    original = copy.deepcopy(raw)
    schema = {"name": "projection", "description": "Probe.", "parameters": raw}
    exposed = sanitize_tool_schemas([{"type": "function", "function": schema}])[0]["function"]["parameters"]
    assert set(exposed["properties"]) == {"wire_key", "alias", "wire_key_2", "common_flag", "guess", "mode"}
    assert exposed["required"] == ["wire_key", "common_flag"]
    assert "oneOf" not in exposed
    Draft202012Validator.check_schema(exposed)
    resolver = DRAFT202012.create_resource(exposed)
    lookup = Registry().resolver_with_root(resolver)
    for ref in _references(exposed):
        lookup.lookup(ref)
    Draft202012Validator(exposed).validate({
        "wire_key": "owned", "alias": 7, "wire_key_2": 7, "common_flag": True,
    })

    registry = ToolRegistry()
    registry.register(name="projection", toolset="projection-test", schema=schema, handler=lambda args: "{}")
    monkeypatch.setattr(arg_coercion, "registry", registry)
    args = {"wire_key": "owned", "wire_key_2": "7", "common_flag": "true", "guess": {"a_b": "ambiguous"}}
    wire = arg_coercion.coerce_tool_args("projection", args)
    assert wire == {"wire_key": "owned", "wire key": 7, "common flag": True, "guess": {"a_b": "ambiguous"}}
    Draft202012Validator(raw).validate(wire)
    assert raw == original


def _references(node):
    if isinstance(node, dict):
        if isinstance(ref := node.get("$ref"), str) and ref.startswith("#"):
            yield ref
        for value in node.values():
            yield from _references(value)
    elif isinstance(node, list):
        for value in node:
            yield from _references(value)


def test_mcp_projection_keeps_composed_requirements_and_nested_wire_names(monkeypatch):
    item = {"type": "object", "properties": {"wire key": {"type": "string"}}, "required": ["wire key"]}
    raw = {
        "type": "object", "required": ["rows"],
        "$defs": {"base": {"properties": {"from ref": {"type": "string"}}}},
        "oneOf": [
            {"$ref": "#/$defs/base", "properties": {"a b": {"type": "string"}},
             "allOf": [{"properties": {"rows": {"type": "array", "items": item, "minItems": 1}},
                        "required": ["from ref", "a b"]}]},
            {"properties": {"a@b": {"type": "string"}, "rows": {"type": "array", "items": item, "minItems": 2},
                            "from ref": {"type": "string"}}, "required": ["from ref"]},
        ],
    }
    original = copy.deepcopy(raw)
    converted = _convert_mcp_schema("probe", SimpleNamespace(name="batch", description="Batch.", inputSchema=raw))
    exposed = sanitize_tool_schemas([{"type": "function", "function": converted}])[0]["function"]["parameters"]
    assert exposed["required"] == ["rows", "from_ref"]
    assert set(exposed["properties"]) == {"a_b", "a_b_2", "from_ref", "rows"}
    registry = ToolRegistry()
    registry.register(name=converted["name"], toolset="probe", schema=converted, handler=lambda args: "{}")
    monkeypatch.setattr(arg_coercion, "registry", registry)
    wire = arg_coercion.coerce_tool_args(converted["name"], {
        "from_ref": "x", "a_b_2": "y", "rows": [{"wire_key": "value"}, {"wire_key": "second"}],
    })
    assert wire == {"from ref": "x", "a@b": "y", "rows": [{"wire key": "value"}, {"wire key": "second"}]}
    Draft202012Validator(raw).validate(wire)
    assert raw == original


def test_projected_objects_coerce_only_unambiguous_nested_values(monkeypatch):
    raw = {"anyOf": [
        {"properties": {"n": kind, "data": {"type": "object", "properties": {
            "ids": {"type": "array"}, "value": {"type": value_type},
        }}}} for kind, value_type in [("integer", "string"), ("boolean", "array")]
    ]}
    registry = ToolRegistry()
    registry.register(name="nested", toolset="probe", schema={"name": "nested", "parameters": raw},
                      handler=lambda args: "{}")
    monkeypatch.setattr(arg_coercion, "registry", registry)
    wire = arg_coercion.coerce_tool_args("nested", {"n": "42", "data": {"ids": "[1]", "value": "[2]"}})
    assert wire == {"n": 42, "data": {"ids": [1], "value": "[2]"}}
