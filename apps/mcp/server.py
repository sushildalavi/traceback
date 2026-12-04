"""Serve one recorded incident to any MCP client over stdio.

    uv run --extra agent python -m apps.mcp.server --caseDir <directory with the case parquet files>

Only read-only tools are exposed. Source code inspection and laboratory fault controls are not.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from evaluations.adapters.rcaeval import loadCase
from tracebackEngine.diagnosticTools.base import ToolRegistry
from tracebackEngine.diagnosticTools.registry import defaultRegistry
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.ingestion.recorded import RecordedTelemetrySource
from tracebackEngine.investigation.signatureRanker import DEFAULT_MODEL, SignatureRanker, signatureFeatures

RANK_TOOL = "rankRootCauses"


def toolList(registry: ToolRegistry) -> list[types.Tool]:
    out = [
        types.Tool(
            name=RANK_TOOL,
            description="Rank services by how likely each is the root cause, from metric shifts. Not a probability.",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
        )
    ]
    for name in registry.names():
        tool = registry.get(name)
        assert tool is not None
        out.append(types.Tool(name=name, description=tool.description, inputSchema=tool.inputModel.model_json_schema()))
    return out


async def callTool(ws: Workspace, registry: ToolRegistry, name: str, arguments: dict[str, Any]) -> str:
    if name == RANK_TOOL:
        ranked = SignatureRanker.load(DEFAULT_MODEL).rank(signatureFeatures(ws))
        return json.dumps([{"service": c.service, "score": c.score, "why": c.rationale} for c in ranked[:5]])
    result = await registry.execute(ws, name, arguments)
    if result.error:
        raise ValueError(result.error)
    evidence = [{"id": e.evidenceId, "service": e.service, "observation": e.observation} for e in result.evidence]
    return json.dumps({"summary": result.summary, "data": result.data, "evidence": evidence})


def buildServer(ws: Workspace) -> Server:
    registry = defaultRegistry().without("inspectSourceCode")
    server: Server = Server("traceback")

    @server.list_tools()
    async def listTools() -> list[types.Tool]:
        return toolList(registry)

    @server.call_tool()
    async def call(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
        return [types.TextContent(type="text", text=await callTool(ws, registry, name, arguments))]

    return server


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--caseDir", type=Path, required=True)
    args = parser.parse_args()
    caseDir = args.caseDir.resolve()  # `--caseDir .` has an empty name
    snapshot, incident = loadCase(caseDir, caseDir.name)
    ws = await Workspace.load(RecordedTelemetrySource(snapshot), incident)
    server = buildServer(ws)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
