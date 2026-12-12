"""Root-union visibility and wire ownership through real model-tool consumers."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

from jsonschema import Draft202012Validator

from tools.mcp_tool_schema import _convert_mcp_schema
from tools.registry import ToolRegistry


def test_whoop_union_survives_definitions_cache_and_tool_describe(monkeypatch):
    import model_tools

    raw = json.loads((Path(__file__).parent / "fixtures" / "whoop_feedback_input_schema.json").read_text())
    snapshot = copy.deepcopy(raw)
    converted = _convert_mcp_schema("whoop-journal", SimpleNamespace(
        name="whoop_feedback", description="Submit feedback.", inputSchema=raw))
    registered_snapshot = copy.deepcopy(converted)
    registry = ToolRegistry()
    name = converted["name"]
    registry.register(name=name, toolset="mcp_schema_test", schema=converted, handler=lambda args: "{}")
    monkeypatch.setattr(model_tools, "registry", registry)
    monkeypatch.setattr("tools.registry.registry", registry)
    monkeypatch.setattr(model_tools, "_select_tool_names", lambda *args: [name])
    model_tools._clear_tool_defs_cache()
    try:
        uncached = model_tools.get_tool_definitions(quiet_mode=False, skip_tool_search_assembly=True)
        cached = model_tools.get_tool_definitions(quiet_mode=True, skip_tool_search_assembly=True)
        cache_hit = model_tools.get_tool_definitions(quiet_mode=True, skip_tool_search_assembly=True)
        assert uncached == cached == cache_hit
        parameters = uncached[0]["function"]["parameters"]
        # Field constraints come from the server, not a snapshot of today's catalog.
        server_fields = {**raw["anyOf"][0]["properties"], **raw["anyOf"][1]["properties"]}
        assert set(server_fields) == {"title", "description", "call_id", "confirm", "draft_id"}
        assert parameters["properties"] == server_fields
        assert parameters["required"] == []
        assert "anyOf" not in parameters
        Draft202012Validator.check_schema(parameters)
        result = model_tools.handle_function_call("tool_describe", {"names": [name]},
            skip_pre_tool_call_hook=True, skip_tool_request_middleware=True,
            skip_tool_execution_middleware=True)
        assert json.loads(result)["tools"][name]["parameters"] == parameters
        assert raw == snapshot
        assert registry.get_schema(name) == registered_snapshot
        server = Draft202012Validator(registry.get_schema(name)["parameters"])
        draft = {"title": "Bug", "description": "Details"}
        confirmation = {"confirm": True, "draft_id": "12345678-1234-1234-1234-123456789abc"}
        server.validate(draft)
        server.validate(confirmation)
        assert not server.is_valid({"confirm": True})
        assert not server.is_valid({**draft, **confirmation})
    finally:
        model_tools._clear_tool_defs_cache()


def test_projected_types_dispatch_without_stealing_or_guessing_wire_fields(monkeypatch):
    import model_tools
    from tools import arg_coercion

    owned = {"type": "object", "properties": {"a_b": {"type": "integer"},
             "mixed child": {"anyOf": [{"type": "object"}, {"type": "string"}]}},
             "required": ["a_b"], "anyOf": [
                 {"properties": {"a b": {"type": "string"}, "fixed key": {"type": "string"}}},
                 {"properties": {"a@b": {"type": "integer"}, "fixed key": {"type": "string"}}},
             ]}
    selected = {"type": "object", "oneOf": [
        {"properties": {"mode": {"anyOf": [{"const": "left"}, {"type": "null"}]},
                        "a b": {"type": "string"}}, "required": ["mode", "a b"], "additionalProperties": False},
        {"properties": {"mode": {"anyOf": [{"const": "right"}, {"type": "null"}]},
                        "a@b": {"type": "string"}}, "required": ["mode", "a@b"], "additionalProperties": False},
    ]}
    ambiguous = {"type": "object", "anyOf": [
        {"properties": {"a b": {"type": "string"}, "fixed key": {"type": "string"}},
         "required": ["a b"], "additionalProperties": False},
        {"properties": {"a@b": {"type": "string"}, "fixed key": {"type": "string"}},
         "required": ["a@b"], "additionalProperties": False},
    ]}
    payload = {"anyOf": [
        {"type": "array", "items": {"type": "object",
            "properties": {"bad key": {"type": "string"}},
            "required": ["bad key"], "additionalProperties": False}},
        {"type": "string"},
    ]}
    common = {"owned": owned, "selected": selected, "ambiguous": ambiguous, "payload": payload,
              "container payload": {"oneOf": [payload["anyOf"][0], {"type": "object",
                  "properties": {"bad key": {"type": "string"}},
                  "required": ["bad key"], "additionalProperties": False}]},
              "mixed object": {"oneOf": [{"type": "string"}, owned]},
              "mixed types": {"type": ["object", "string"]},
              "opaque payload": {"anyOf": [payload["anyOf"][0], {"$ref": "#/$defs/opaque"}]},
              # A local $ref'd object keeps its renamed keys reversible through the projection.
              "ref item": {"$ref": "#/$defs/item"}}
    raw = {"$defs": {"opaque": {"type": "string"}, "item": {"type": "object",
               "properties": {"bad key": {"type": "string"}}, "required": ["bad key"]}}, "oneOf": [
        {"type": "object", "properties": {**common, "mode": {"const": "now"},
            "confirm flag": "boolean",
            "nullable flag": {"type": ["boolean", "null"]}}, "required": ["mode", "confirm flag"]},
        {"type": "object", "properties": {**common, "mode": {"const": "draft"},
            "confirm flag": {"type": "boolean", "enum": [True, False]},
            "nullable flag": {"type": "boolean", "const": True}}, "required": ["mode", "confirm flag"]},
    ]}
    snapshot = copy.deepcopy(raw)
    # Register raw fragments directly: MCP conversion already collapses nullable
    # discriminators and would hide the model/dispatch normalization mismatch.
    converted = {"name": "normalization_probe", "description": "Inspect arguments.", "parameters": raw}
    received = []
    registered_snapshot = copy.deepcopy(converted)
    registry = ToolRegistry()
    name = converted["name"]
    registry.register(name=name, toolset="mcp_schema_test", schema=converted,
        handler=lambda args: received.append(copy.deepcopy(args)) or "{}")
    monkeypatch.setattr(model_tools, "registry", registry)
    monkeypatch.setattr(arg_coercion, "registry", registry)
    monkeypatch.setattr(model_tools, "_select_tool_names", lambda *args: [name])
    parameters = model_tools.get_tool_definitions(quiet_mode=False, skip_tool_search_assembly=True)[0]["function"]["parameters"]
    exposed = parameters["properties"]
    assert exposed["confirm_flag"]["type"] == raw["oneOf"][0]["properties"]["confirm flag"]
    assert exposed["confirm_flag"]["anyOf"] == [
        {"type": "boolean"}, raw["oneOf"][1]["properties"]["confirm flag"]]
    assert exposed["nullable_flag"] == {"type": "boolean", "nullable": True, "anyOf": [
        {"type": "boolean", "nullable": True}, raw["oneOf"][1]["properties"]["nullable flag"]]}
    assert exposed["owned"]["properties"]["a_b"] == owned["properties"]["a_b"]
    assert exposed["selected"]["oneOf"][1]["properties"]["a_b"] == selected["oneOf"][1]["properties"]["a@b"]
    assert exposed["selected"]["oneOf"][1]["properties"]["mode"] == {"const": "right", "nullable": True}
    assert exposed["payload"]["anyOf"][0]["items"] == {"type": "object",
        "properties": {"bad_key": payload["anyOf"][0]["items"]["properties"]["bad key"]},
        "required": ["bad_key"], "additionalProperties": False}
    assert parameters["required"] == ["mode", "confirm_flag"]
    Draft202012Validator.check_schema(parameters)

    args = {"mode": "now", "confirm_flag": "true", "nullable_flag": "true",
            "owned": {"a_b": 7, "fixed_key": "owned sibling", "mixed_child": '{"x":1}'},
            "selected": {"mode": "right", "a_b": "chosen"},
            "payload": [{"bad_key": "array item"}], "ref_item": {"bad_key": "ref value"}}
    result = model_tools.handle_function_call(name, copy.deepcopy(args),
        skip_pre_tool_call_hook=True, skip_tool_request_middleware=True,
        skip_tool_execution_middleware=True)
    assert json.loads(result) == {}
    wire = {"mode": "now", "confirm flag": True, "nullable flag": True,
            "owned": {"a_b": 7, "fixed key": "owned sibling", "mixed child": '{"x":1}'},
            "selected": {"mode": "right", "a@b": "chosen"},
            "payload": [{"bad key": "array item"}], "ref item": {"bad key": "ref value"}}
    assert received == [wire]
    # Bare-string shorthand is not JSON Schema; spell that fragment out solely
    # for validation, retaining the server's unions and every real constraint.
    validation_schema = copy.deepcopy(raw)
    validation_schema["oneOf"][0]["properties"]["confirm flag"] = {"type": "boolean"}
    server = Draft202012Validator(validation_schema)
    server.validate(wire)

    # Same model spelling and type fit both wire names: do not guess, but still
    # reverse the agreed sibling. The original server, not the projection, rejects it.
    args["ambiguous"] = {"a_b": "uncertain", "fixed_key": "agreed sibling"}
    args["nullable_flag"] = "null"
    args["selected"] = {"mode": None, "a_b": "uncertain"}
    result = model_tools.handle_function_call(name, copy.deepcopy(args),
        skip_pre_tool_call_hook=True, skip_tool_request_middleware=True,
        skip_tool_execution_middleware=True)
    assert json.loads(result) == {}
    ambiguous_wire = {**wire, "nullable flag": None, "selected": {"mode": None, "a_b": "uncertain"},
                      "ambiguous": {"a_b": "uncertain", "fixed key": "agreed sibling"}}
    assert received == [wire, ambiguous_wire]
    assert not server.is_valid(ambiguous_wire)
    # Mixed/opaque contracts accept JSON-looking strings without inferring intent.
    # Container-only contracts decode model spelling before the single reversal.
    encoded_args = copy.deepcopy(args)
    encoded_args.pop("ambiguous")
    encoded_args["nullable_flag"] = "true"
    encoded_args["selected"] = json.dumps({"mode": "right", "a_b": "chosen"})
    encoded_args["owned"] = json.dumps(args["owned"])
    encoded_args["payload"] = json.dumps(args["payload"])
    encoded_args["container_payload"] = json.dumps(args["payload"])
    encoded_args["mixed_object"] = json.dumps(args["owned"])
    encoded_args["mixed_types"] = '{"x":1}'
    encoded_args["opaque_payload"] = json.dumps(args["payload"])
    encoded_wire = {**wire, "payload": encoded_args["payload"],
                    "container payload": wire["payload"], "mixed object": encoded_args["mixed_object"],
                    "mixed types": encoded_args["mixed_types"], "opaque payload": encoded_args["opaque_payload"]}
    result = model_tools.handle_function_call(name, encoded_args,
        skip_pre_tool_call_hook=True, skip_tool_request_middleware=True,
        skip_tool_execution_middleware=True)
    assert json.loads(result) == {}
    assert received == [wire, ambiguous_wire, encoded_wire]
    server.validate(received[-1])
    object_args = copy.deepcopy(encoded_args)
    object_args["container_payload"] = json.dumps({"bad_key": "object item"})
    result = model_tools.handle_function_call(name, object_args,
        skip_pre_tool_call_hook=True, skip_tool_request_middleware=True,
        skip_tool_execution_middleware=True)
    assert json.loads(result) == {}
    assert received[-1] == {**encoded_wire, "container payload": {"bad key": "object item"}}
    server.validate(received[-1])
    assert raw == snapshot
    assert registry.get_schema(name) == registered_snapshot


def test_root_union_of_local_refs_projects_fields_and_round_trips_args(monkeypatch):
    """A root anyOf of ``$ref`` branches exposes the referenced fields and reverses renamed keys."""
    from tools import arg_coercion
    from tools.schema_sanitizer import sanitize_tool_schemas

    raw = {"$defs": {
        "draft": {"type": "object", "properties": {"bad key": {"type": "string"}}, "required": ["bad key"]},
        "confirm": {"type": "object", "properties": {"confirm": {"type": "boolean"}}, "required": ["confirm"]}},
        "anyOf": [{"$ref": "#/$defs/draft"}, {"$ref": "#/$defs/confirm"}]}
    snapshot = copy.deepcopy(raw)
    schema = {"name": "ref_union_probe", "description": "Probe.", "parameters": raw}
    exposed = sanitize_tool_schemas([{"type": "function", "function": copy.deepcopy(schema)}])[0]["function"]["parameters"]
    assert set(exposed["properties"]) == {"bad_key", "confirm"}
    assert "anyOf" not in exposed

    registry = ToolRegistry()
    registry.register(name="ref_union_probe", toolset="mcp_schema_test", schema=schema, handler=lambda args: "{}")
    monkeypatch.setattr(arg_coercion, "registry", registry)
    assert arg_coercion.coerce_tool_args("ref_union_probe", {"bad_key": "x"}) == {"bad key": "x"}
    assert arg_coercion.coerce_tool_args("ref_union_probe", {"confirm": "true"}) == {"confirm": True}
    assert raw == snapshot


def test_refs_into_a_removed_root_arm_are_inlined_not_left_dangling():
    """The root ``anyOf`` is removed for strict providers, so a ``#/anyOf/0`` reference elsewhere
    in the schema (zod-to-json-schema emits these) would point at nothing."""
    from tools.schema_sanitizer import sanitize_tool_schemas

    raw = {"type": "object", "properties": {"item": {"$ref": "#/anyOf/0"}},
           "anyOf": [{"type": "object", "properties": {"a": {"type": "string"}}},
                     {"type": "object", "properties": {"b": {"type": "integer"}}}]}
    snapshot = copy.deepcopy(raw)
    schema = {"name": "removed_arm_probe", "description": "Probe.", "parameters": raw}

    exposed = sanitize_tool_schemas([{"type": "function", "function": schema}])[0]["function"]["parameters"]

    assert "anyOf" not in exposed
    assert exposed["properties"]["item"]["properties"] == {"a": {"type": "string"}}
    assert "#/anyOf/0" not in json.dumps(exposed)
    assert raw == snapshot


def test_mcp_normalization_keeps_a_root_required_field_that_only_a_union_arm_declares():
    """``required`` is pruned to declared properties before the provider sanitizer projects the
    arms' fields, so the MCP path must project first or the model loses the requirement."""
    from tools.mcp_tool_schema import _normalize_mcp_input_schema
    from tools.schema_sanitizer import sanitize_tool_schemas

    raw = {"type": "object", "required": ["a"],
           "anyOf": [{"type": "object", "properties": {"a": {"type": "string"}}},
                     {"type": "object", "properties": {"b": {"type": "integer"}}}]}
    normalized = _normalize_mcp_input_schema(raw)
    assert normalized["required"] == ["a"]
    assert set(normalized["properties"]) == {"a", "b"}
    schema = {"name": "mcp_required_probe", "description": "Probe.", "parameters": normalized}

    exposed = sanitize_tool_schemas([{"type": "function", "function": schema}])[0]["function"]["parameters"]

    assert exposed["required"] == ["a"]
    assert set(exposed["properties"]) == {"a", "b"}
