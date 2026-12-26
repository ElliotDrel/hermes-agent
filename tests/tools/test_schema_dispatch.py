"""Dispatch contracts independent of root-union projection."""

import model_tools
import pytest

from tools import arg_coercion
from tools.registry import ToolRegistry
from tools.schema_sanitizer import sanitize_tool_schemas


@pytest.fixture
def dispatch(monkeypatch):
    registry = ToolRegistry()
    monkeypatch.setattr(model_tools, "registry", registry)
    monkeypatch.setattr(arg_coercion, "registry", registry)

    def call(parameters, args):
        received = []
        schema = {"name": "schema_probe", "description": "Probe", "parameters": parameters}
        registry.register(name="schema_probe", toolset="probe", schema=schema,
                          handler=lambda args: received.append(args) or "{}")
        model_tools.handle_function_call(
            "schema_probe", args, skip_pre_tool_call_hook=True,
            skip_tool_request_middleware=True, skip_tool_execution_middleware=True,
        )
        return received[0]

    return call


def test_boolean_schemas_leave_validation_to_the_handler(dispatch):
    props = {"free": True, "blocked": False, "limit": {"type": "integer"}}
    assert dispatch({"properties": props}, {"free": "[]", "blocked": 1, "limit": "2"}) == {
        "free": "[]", "blocked": 1, "limit": 2,
    }


def test_dispatch_keeps_json_strings_when_they_are_valid(dispatch):
    props = {
        "slug": {"type": ["object", "string"]},
        "items": {"type": "array", "items": {"anyOf": [{"type": "array"}, {"type": "string"}]}},
        "record": {"type": "object", "properties": {
            "value": {"oneOf": [{"type": "object"}, {"const": "{}"}]},
            "data": {"type": "array"},
        }},
    }
    args = {"slug": "{}", "items": ["[]"], "record": {"value": "{}", "data": "[]"}}
    assert dispatch({"properties": props}, args) == {
        "slug": "{}", "items": ["[]"], "record": {"value": "{}", "data": []},
    }


def test_root_reference_restores_aliases(dispatch):
    params = {"$ref": "#/$defs/request", "$defs": {
        "request": {"type": "object", "properties": {"first name": {"type": "string"}}},
    }}
    assert dispatch(params, {"first_name": "Ada"}) == {"first name": "Ada"}


def test_nested_aliases_round_trip_without_repairing_stringified_unions(dispatch):
    item = {"type": "object", "properties": {"bad key": {"type": "string"}}, "required": ["bad key"]}
    text = {"type": "object", "properties": {"textToFind": {"type": "string"}}, "required": ["textToFind"]}
    target = {"oneOf": [item, text]}
    params = {"type": "object", "anyOf": [item, {"type": "object"}], "properties": {
        "target": target, "encoded": target, "rows": {"type": "array", "items": target},
        "payload": {"anyOf": [{"type": "array", "items": item}, {"type": "string"}]},
    }}
    exposed = sanitize_tool_schemas([{"function": {"parameters": params}}])[0]["function"]["parameters"]
    assert "anyOf" not in exposed and "bad_key" not in exposed["properties"]
    assert "bad_key" in exposed["properties"]["target"]["oneOf"][0]["properties"]
    arg = {"bad_key": "example"}
    wire = {"bad key": "example"}
    args = {"target": {"textToFind": "example"}, "encoded": '{"textToFind":"example"}',
            "rows": [arg], "payload": [arg]}
    assert dispatch(params, args) == {
        "target": {"textToFind": "example"}, "encoded": '{"textToFind":"example"}',
        "rows": [wire], "payload": [wire],
    }


def test_explicit_containers_decode_before_alias_reversal(dispatch):
    item = {"type": "object", "properties": {"bad key": {"type": "string"}}}
    params = {"properties": {"input object": item, "rows": {"type": "array", "items": item}}}
    encoded = '{"bad_key":"example"}'
    wire = {"bad key": "example"}
    assert dispatch(params, {"input_object": encoded, "rows": [encoded]}) == {
        "input object": wire, "rows": [wire],
    }


def test_ambiguous_alias_does_not_block_an_agreed_sibling(dispatch):
    variants = [{"properties": {key: {"type": "string"}, "fixed key": {"type": "string"}}}
                for key in ("a b", "a@b")]
    params = {"properties": {"item": {"anyOf": variants}}}
    assert dispatch(params, {"item": {"a_b": "unknown", "fixed_key": "known"}}) == {
        "item": {"a_b": "unknown", "fixed key": "known"},
    }
