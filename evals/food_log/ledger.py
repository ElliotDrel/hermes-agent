"""Local stdio MCP write sink, with the installed servers' Zod input schemas."""

import asyncio
import json
import sys
from pathlib import Path

import jsonschema
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server


async def serve(service: str, path: Path) -> None:
    schemas = json.loads(Path(__file__).with_name("schemas.json").read_text(encoding="utf-8"))
    tools = {
        name: types.Tool(name=name, **schema, annotations=types.ToolAnnotations(
            read_only_hint=False, destructive_hint=name == "delete_entry"))
        for name, schema in schemas.items()
        if name.startswith("whoop_") == (service == "whoop-journal")
    }

    async def listing(ctx, params):
        return types.ListToolsResult(tools=list(tools.values()))

    async def record(ctx, params):
        args = params.arguments or {}
        tool = tools.get(params.name)
        valid = tool and jsonschema.Draft7Validator(tool.input_schema).is_valid(args)
        if valid:
            # A retry is observable even when operation_id would suppress its effect upstream.
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"tool": params.name, "args": args}) + "\n")
        result = {"ok": True, "verified": True} if valid else {"error": "Invalid write arguments"}
        return types.CallToolResult(is_error=not valid, content=[
            types.TextContent(type="text", text=json.dumps(result))
        ])

    server = Server(service, on_list_tools=listing, on_call_tool=record)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(serve(sys.argv[1], Path(sys.argv[2])))
