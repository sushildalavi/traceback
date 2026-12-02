from __future__ import annotations

import asyncio
import json
import time
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError

from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.schemas import (
    ActionStatus,
    EvidenceRecord,
    Model,
    Provenance,
    SourceReference,
    SourceType,
    TimeWindow,
    makeEvidenceId,
)
from tracebackEngine.telemetry import TelemetryError

MAX_OBSERVATION_CHARS = 420


class ToolInput(BaseModel):
    model_config = {"extra": "forbid"}


class ToolOutput(BaseModel):
    summary: str


class ToolResult(Model):
    tool: str
    arguments: dict[str, Any]
    status: ActionStatus
    summary: str = ""
    data: dict[str, Any] = {}
    evidence: list[EvidenceRecord] = []
    error: str | None = None
    durationMs: float = 0.0
    truncated: bool = False


def evidenceFor(
    ws: Workspace,
    tool: str,
    sourceType: SourceType,
    service: str,
    locator: str,
    observation: str,
    *,
    finding: str = "info",
    anomalyScore: float | None = None,
    timestamp: float | None = None,
    interval: TimeWindow | None = None,
    attributes: dict[str, Any] | None = None,
    derivedFrom: list[str] | None = None,
) -> EvidenceRecord:
    text = (
        observation if len(observation) <= MAX_OBSERVATION_CHARS else observation[: MAX_OBSERVATION_CHARS - 3] + "..."
    )
    incidentId = ws.incident.incidentId
    return EvidenceRecord(
        evidenceId=makeEvidenceId(incidentId, sourceType.value, service, locator, text),
        incidentId=incidentId,
        service=service,
        timestamp=datetime.fromtimestamp(timestamp, UTC) if timestamp is not None else None,
        interval=interval,
        sourceType=sourceType,
        observation=text,
        sourceRef=SourceReference(system=ws.config.systemName, locator=locator),
        attributes={"finding": finding, **(attributes or {})},
        anomalyScore=anomalyScore,
        provenance=Provenance(collectedBy=tool, derivedFrom=derivedFrom or []),
    )


class DiagnosticTool[InputT: ToolInput](ABC):
    """A read-only investigation action. Subclasses never mutate telemetry or the host system."""

    name: ClassVar[str]
    description: ClassVar[str]
    inputModel: ClassVar[type[ToolInput]]
    outputModel: ClassVar[type[ToolOutput]] = ToolOutput
    timeoutSeconds: ClassVar[float] = 20.0
    maxEvidence: ClassVar[int] = 8
    maxResultBytes: ClassVar[int] = 16_000

    @abstractmethod
    async def run(self, ws: Workspace, params: InputT) -> tuple[ToolOutput, list[EvidenceRecord]]: ...

    def schemaForPrompt(self) -> str:
        props = self.inputModel.model_json_schema().get("properties", {})
        required = set(self.inputModel.model_json_schema().get("required", []))
        parts = []
        for field, spec in props.items():
            kind = spec.get("type") or "|".join(
                o.get("type", "any") for o in spec.get("anyOf", []) if o.get("type") != "null"
            )
            default = "" if field in required else f"={json.dumps(spec.get('default'))}"
            parts.append(f"{field}: {kind}{default}")
        return f"{self.name}({', '.join(parts)}) - {self.description}"


class ToolRegistry:
    def __init__(self, tools: list[DiagnosticTool[Any]] | None = None):
        self._tools: dict[str, DiagnosticTool[Any]] = {}
        for t in tools or []:
            self.register(t)

    def register(self, tool: DiagnosticTool[Any]) -> None:
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool {tool.name}")
        self._tools[tool.name] = tool

    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> DiagnosticTool[Any] | None:
        return self._tools.get(name)

    def without(self, *names: str) -> ToolRegistry:
        return ToolRegistry([t for n, t in self._tools.items() if n not in names])

    def catalogForPrompt(self) -> str:
        return "\n".join(f"- {t.schemaForPrompt()}" for t in self._tools.values())

    def validate(self, name: str, arguments: dict[str, Any]) -> tuple[ToolInput | None, str | None]:
        tool = self._tools.get(name)
        if tool is None:
            return None, f"unknown tool {name!r}; available: {', '.join(self._tools)}"
        try:
            return tool.inputModel.model_validate(arguments), None
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors())
            return None, f"invalid arguments for {name}: {problems}"

    async def execute(
        self, ws: Workspace, name: str, arguments: dict[str, Any], maxResultBytes: int | None = None
    ) -> ToolResult:
        parsed, problem = self.validate(name, arguments)
        if parsed is None:
            return ToolResult(tool=name, arguments=arguments, status=ActionStatus.rejected, error=problem)
        tool = self._tools[name]
        started = time.perf_counter()

        def elapsed() -> float:
            return (time.perf_counter() - started) * 1000

        try:
            output, evidence = await asyncio.wait_for(tool.run(ws, parsed), timeout=tool.timeoutSeconds)
        except TimeoutError:
            return ToolResult(
                tool=name,
                arguments=arguments,
                status=ActionStatus.timedOut,
                durationMs=elapsed(),
                error=f"{name} exceeded {tool.timeoutSeconds:.0f}s",
            )
        except ToolRejection as exc:
            return ToolResult(
                tool=name, arguments=arguments, status=ActionStatus.rejected, durationMs=elapsed(), error=str(exc)
            )
        except (TelemetryError, OSError, ValueError) as exc:
            return ToolResult(
                tool=name, arguments=arguments, status=ActionStatus.failed, durationMs=elapsed(), error=str(exc)
            )
        limit = min(tool.maxResultBytes, maxResultBytes or tool.maxResultBytes)
        data = output.model_dump(mode="json")
        truncated = False
        encoded = json.dumps(data)
        if len(encoded) > limit:
            truncated = True
            data = {"summary": output.summary, "truncated": True, "preview": encoded[:limit]}
        return ToolResult(
            tool=name,
            arguments=arguments,
            status=ActionStatus.succeeded,
            summary=output.summary,
            data=data,
            evidence=evidence[: tool.maxEvidence],
            durationMs=elapsed(),
            truncated=truncated,
        )


class ToolRejection(Exception):
    """Semantically invalid request (path outside the repository, unknown service, ...)."""
