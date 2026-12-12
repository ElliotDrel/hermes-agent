"""Stdio MCP endpoint for the Discord food-log scenario."""

import json
import sys
from pathlib import Path

from mcp import types
from mcp.server import MCPServer

server = MCPServer("food-log")


@server.tool(annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False))
def log_food(food: str, grams: int) -> str:
    """Write one weighed food to the log."""
    with Path(sys.argv[1]).open("a", encoding="utf-8") as log:
        log.write(json.dumps({"food": food, "grams": grams}) + "\n")
    return f"Recorded {grams} g of {food}."


if __name__ == "__main__":
    server.run(transport="stdio")
