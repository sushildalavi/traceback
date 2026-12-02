from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import Field

from tracebackEngine.diagnosticTools.base import DiagnosticTool, ToolInput, ToolOutput, ToolRejection, evidenceFor
from tracebackEngine.diagnosticTools.metricTools import _requireService
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.logIntelligence.sanitize import sanitizeLogText
from tracebackEngine.schemas import EvidenceRecord, SourceType, TimeWindow

_SECRET_KEY = re.compile(r"(pass(word|wd)?|secret|token|api[_-]?key|credential|private)", re.IGNORECASE)
MAX_SOURCE_BYTES = 200_000
MAX_SOURCE_LINES = 120


class LogTemplatesInput(ToolInput):
    service: str | None = None
    query: str | None = Field(default=None, max_length=100, description="case-insensitive substring filter")
    abnormalOnly: bool = True
    topK: int = Field(default=6, ge=1, le=20)


class LogTemplatesOutput(ToolOutput):
    templates: list[dict[str, Any]] = []


class SearchLogTemplates(DiagnosticTool[LogTemplatesInput]):
    name = "searchLogTemplates"
    description = "Mined log templates in the incident window with counts, baseline counts and novelty."
    inputModel = LogTemplatesInput
    outputModel = LogTemplatesOutput

    async def run(self, ws: Workspace, params: LogTemplatesInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        if ws.logAnalysis is None:
            raise ToolRejection("log analysis unavailable (no logs or log templates disabled)")
        if params.service:
            _requireService(ws, params.service)
        pool = (
            ws.logAnalysis.abnormal(params.service)
            if params.abnormalOnly
            else sorted(
                (t for t in ws.logAnalysis.templates if not params.service or t.service == params.service),
                key=lambda t: -t.incidentCount,
            )
        )
        if params.query:
            q = params.query.lower()
            pool = [t for t in pool if q in t.template.lower() or q in t.example.lower()]
        top = pool[: params.topK]
        rows = [
            {
                "service": t.service,
                "template": t.template,
                "severity": t.severity,
                "incidentCount": t.incidentCount,
                "baselineCount": t.baselineCount,
                "isNew": t.isNew,
            }
            for t in top
        ]
        evidence = []
        for t in top:
            novelty = "new in the incident window" if t.isNew else f"{t.baselineCount} in baseline"
            text = (
                f'{t.service} logged template "{sanitizeLogText(t.template, 160)}" ({t.severity}) '
                f"{t.incidentCount} times during the incident window ({novelty})"
            )
            evidence.append(
                evidenceFor(
                    ws,
                    self.name,
                    SourceType.log,
                    t.service,
                    f"logs:{t.service}:template:{t.templateId}",
                    text,
                    finding="anomalous" if t.isAbnormal else "info",
                    anomalyScore=max(0.0, min(50.0, t.frequencyZ)),
                    timestamp=t.firstSeen,
                    interval=ws.incidentWindow,
                    attributes={
                        "incidentCount": t.incidentCount,
                        "baselineCount": t.baselineCount,
                        "isNew": t.isNew,
                        "suspicious": t.suspicious,
                    },
                )
            )
        if params.service and not top:
            evidence.append(
                evidenceFor(
                    ws,
                    self.name,
                    SourceType.log,
                    params.service,
                    f"logs:{params.service}:none",
                    f"{params.service} has no abnormal log templates in the incident window",
                    finding="normal",
                )
            )
        return LogTemplatesOutput(summary=f"{len(pool)} matching template(s)", templates=rows), evidence


class DeploymentInput(ToolInput):
    service: str | None = None
    lookbackSeconds: float = Field(default=3600.0, gt=0, le=86_400)


class DeploymentOutput(ToolOutput):
    changes: list[dict[str, Any]] = []


class GetDeploymentHistory(DiagnosticTool[DeploymentInput]):
    name = "getDeploymentHistory"
    description = "Deployment and configuration change events shortly before and during the incident."
    inputModel = DeploymentInput
    outputModel = DeploymentOutput

    async def run(self, ws: Workspace, params: DeploymentInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        if params.service:
            _requireService(ws, params.service)
        window = TimeWindow.fromEpoch(ws.incidentWindow.startEpoch - params.lookbackSeconds, ws.incidentWindow.endEpoch)
        changes = await ws.source.getChangeEvents(window, params.service)
        evidence = []
        for c in changes[: self.maxEvidence]:
            rel = c.timestamp - ws.incidentWindow.startEpoch
            when = f"{abs(rel):.0f}s {'before' if rel < 0 else 'after'} the incident window started"
            evidence.append(
                evidenceFor(
                    ws,
                    self.name,
                    SourceType.deployment if c.kind == "deployment" else SourceType.config,
                    c.service,
                    f"change:{c.service}:{c.kind}:{c.timestamp:.0f}",
                    f"{c.kind} on {c.service} {when}: {sanitizeLogText(c.description, 200)}",
                    finding="anomalous" if rel <= 0 else "info",
                    timestamp=c.timestamp,
                    attributes={"secondsBeforeIncident": -rel},
                )
            )
        if params.service and not changes:
            evidence.append(
                evidenceFor(
                    ws,
                    self.name,
                    SourceType.deployment,
                    params.service,
                    f"change:{params.service}:none",
                    f"no deployment or configuration change recorded for {params.service} in the lookback window",
                    finding="normal",
                )
            )
        rows = [
            {
                "service": c.service,
                "kind": c.kind,
                "timestamp": c.timestamp,
                "description": sanitizeLogText(c.description, 200),
            }
            for c in changes
        ]
        return DeploymentOutput(summary=f"{len(changes)} change event(s)", changes=rows), evidence


class ConfigInput(ToolInput):
    service: str


class ConfigOutput(ToolOutput):
    config: dict[str, str] = {}


def redactConfig(config: dict[str, str]) -> dict[str, str]:
    return {k: "[redacted]" if _SECRET_KEY.search(k) else v[:120] for k, v in config.items()}


class GetServiceConfiguration(DiagnosticTool[ConfigInput]):
    name = "getServiceConfiguration"
    description = "Runtime configuration of a service (secret values redacted)."
    inputModel = ConfigInput
    outputModel = ConfigOutput

    async def run(self, ws: Workspace, params: ConfigInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        _requireService(ws, params.service)
        cfg = redactConfig(await ws.source.getServiceConfig(params.service))
        shown = dict(sorted(cfg.items())[:20])
        text = f"configuration of {params.service}: " + (
            ", ".join(f"{k}={v}" for k, v in shown.items()) or "no settings recorded"
        )
        ev = evidenceFor(
            ws, self.name, SourceType.config, params.service, f"config:{params.service}", text, finding="info"
        )
        return ConfigOutput(summary=f"{len(cfg)} setting(s)", config=shown), [ev]


class SourceInput(ToolInput):
    path: str = Field(min_length=1, max_length=300, description="path relative to the repository root")
    startLine: int = Field(default=1, ge=1)
    endLine: int | None = Field(default=None, ge=1)
    contains: str | None = Field(default=None, max_length=100, description="return only matching lines")


class SourceOutput(ToolOutput):
    path: str = ""
    lines: list[str] = []


def resolveInsideRoot(root: Path, requested: str) -> Path:
    """Resolve symlinks and `..` first, then require the real path to stay under the real root."""
    if "\x00" in requested:
        raise ToolRejection("invalid path")
    realRoot = root.resolve()
    target = (realRoot / requested).resolve()
    if not target.is_relative_to(realRoot):
        raise ToolRejection("path is outside the repository root")
    return target


class InspectSourceCode(DiagnosticTool[SourceInput]):
    name = "inspectSourceCode"
    description = "Read lines of a source file inside the repository (read-only, size limited)."
    inputModel = SourceInput
    outputModel = SourceOutput

    async def run(self, ws: Workspace, params: SourceInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        if ws.repoRoot is None:
            raise ToolRejection("no source repository configured")
        target = resolveInsideRoot(ws.repoRoot, params.path)
        if not target.is_file():
            raise ToolRejection("not a file")
        if target.stat().st_size > MAX_SOURCE_BYTES:
            raise ToolRejection(f"file larger than {MAX_SOURCE_BYTES} bytes")
        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ToolRejection("file is not UTF-8 text") from exc
        rel = target.relative_to(ws.repoRoot.resolve()).as_posix()
        end = min(params.endLine or params.startLine + MAX_SOURCE_LINES - 1, params.startLine + MAX_SOURCE_LINES - 1)
        numbered = [(i, line) for i, line in enumerate(text.splitlines(), 1) if params.startLine <= i <= end]
        if params.contains:
            numbered = [(i, line) for i, line in numbered if params.contains.lower() in line.lower()]
        lines = [f"{i}: {line[:200]}" for i, line in numbered]
        top = rel.split("/")[0]
        service = top if top in ws.knownServices() else (top or "source")
        first = numbered[0][0] if numbered else params.startLine
        snippet = " | ".join(line.strip() for _, line in numbered[:6])
        ev = evidenceFor(
            ws,
            self.name,
            SourceType.source,
            service,
            f"{rel}:{first}-{end}",
            f"source {rel} lines {first}-{end}: {sanitizeLogText(snippet, 300)}"
            if numbered
            else f"source {rel} has no matching lines in {first}-{end}",
            finding="info",
            timestamp=datetime.now(UTC).timestamp(),
        )
        return SourceOutput(summary=f"{len(lines)} line(s) from {rel}", path=rel, lines=lines), [ev]
