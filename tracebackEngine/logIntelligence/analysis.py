from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from tracebackEngine.logIntelligence.sanitize import looksLikeInstruction, sanitizeLogText
from tracebackEngine.logIntelligence.templates import TemplateIndex
from tracebackEngine.schemas import LogRecord, TimeWindow

_EXCEPTION = re.compile(r"\b([A-Za-z_][\w.]*(?:Exception|Error|Timeout|Failure))\b")
_SEVERITY_RANK = {"DEBUG": 0, "INFO": 1, "WARN": 2, "WARNING": 2, "ERROR": 3, "CRITICAL": 4, "FATAL": 4}


@dataclass
class TemplateStat:
    service: str
    templateId: int
    template: str
    severity: str
    baselineCount: int
    incidentCount: int
    isNew: bool
    frequencyZ: float
    ratio: float
    firstSeen: float
    example: str
    suspicious: bool = False

    @property
    def isAbnormal(self) -> bool:
        return not self.suspicious and (self.isNew or (self.frequencyZ >= 4.0 and self.ratio >= 3.0))


@dataclass
class ExceptionStat:
    service: str
    exceptionType: str
    count: int
    firstSeen: float


@dataclass
class LogAnalysis:
    templates: list[TemplateStat] = field(default_factory=list)
    exceptions: list[ExceptionStat] = field(default_factory=list)
    # (originService, affectedService) -> number of traces where origin logged a problem first
    propagation: dict[tuple[str, str], int] = field(default_factory=dict)
    clusters: list[list[int]] | None = None  # template indices grouped semantically, when available

    def abnormal(self, service: str | None = None) -> list[TemplateStat]:
        return sorted(
            (t for t in self.templates if t.isAbnormal and (service is None or t.service == service)),
            key=lambda t: (-_SEVERITY_RANK.get(t.severity.upper(), 1), -t.frequencyZ),
        )

    def serviceScore(self, service: str) -> float:
        """0..1 log-evidence strength for a service; instruction-like lines never contribute."""
        abnormal = [t for t in self.abnormal(service) if _SEVERITY_RANK.get(t.severity.upper(), 1) >= 2]
        exceptions = sum(e.count for e in self.exceptions if e.service == service)
        raw = len(abnormal) + math.log1p(exceptions)
        return 1.0 - math.exp(-raw / 3.0)


def analyzeLogs(
    baselineLogs: list[LogRecord],
    incidentLogs: list[LogRecord],
    incidentWindow: TimeWindow,
    baselineWindow: TimeWindow | None = None,
    minNewCount: int = 3,
) -> LogAnalysis:
    index = TemplateIndex()
    baseCount: Counter[tuple[str, int]] = Counter()
    incCount: Counter[tuple[str, int]] = Counter()
    meta: dict[tuple[str, int], dict[str, object]] = {}

    for rec in sorted(baselineLogs, key=lambda r: r.timestamp):
        cid, _ = index.add(rec.message)
        baseCount[(rec.service, cid)] += 1
    for rec in sorted(incidentLogs, key=lambda r: r.timestamp):
        cid, _ = index.add(rec.message)
        key = (rec.service, cid)
        incCount[key] += 1
        m = meta.setdefault(key, {"severity": rec.severity, "firstSeen": rec.timestamp, "example": rec.message})
        if _SEVERITY_RANK.get(rec.severity.upper(), 1) > _SEVERITY_RANK.get(str(m["severity"]).upper(), 1):
            m["severity"] = rec.severity

    baseSeconds = baselineWindow.durationSeconds if baselineWindow else 0.0
    incSeconds = max(incidentWindow.durationSeconds, 1.0)
    analysis = LogAnalysis()
    for key, n in incCount.items():
        service, cid = key
        b = baseCount.get(key, 0)
        expected = (b / baseSeconds) * incSeconds if baseSeconds > 0 else float(b)
        z = (n - expected) / math.sqrt(expected + 1.0)
        example = sanitizeLogText(str(meta[key]["example"]))
        analysis.templates.append(
            TemplateStat(
                service=service,
                templateId=cid,
                template=index.template(cid),
                severity=str(meta[key]["severity"]),
                baselineCount=b,
                incidentCount=n,
                isNew=b == 0 and n >= minNewCount and bool(baselineLogs),
                frequencyZ=z,
                ratio=n / (expected + 1.0),
                firstSeen=float(meta[key]["firstSeen"]),  # type: ignore[arg-type]
                example=example,
                suspicious=looksLikeInstruction(str(meta[key]["example"])),
            )
        )

    analysis.exceptions = _exceptions(incidentLogs)
    analysis.propagation = _propagation(incidentLogs)
    return analysis


def _exceptions(logs: list[LogRecord]) -> list[ExceptionStat]:
    counts: Counter[tuple[str, str]] = Counter()
    first: dict[tuple[str, str], float] = {}
    for r in logs:
        if _SEVERITY_RANK.get(r.severity.upper(), 1) < 3 or looksLikeInstruction(r.message):
            continue
        for name in set(_EXCEPTION.findall(sanitizeLogText(r.message, 500))):
            counts[(r.service, name)] += 1
            first.setdefault((r.service, name), r.timestamp)
    return sorted(
        (ExceptionStat(s, e, c, first[(s, e)]) for (s, e), c in counts.items() if c >= 2),
        key=lambda x: -x.count,
    )


def _propagation(logs: list[LogRecord]) -> dict[tuple[str, str], int]:
    byTrace: dict[str, list[LogRecord]] = defaultdict(list)
    for r in logs:
        if r.traceId and _SEVERITY_RANK.get(r.severity.upper(), 1) >= 2 and not looksLikeInstruction(r.message):
            byTrace[r.traceId].append(r)
    pairs: Counter[tuple[str, str]] = Counter()
    for records in byTrace.values():
        ordered = sorted(records, key=lambda r: r.timestamp)
        origin = ordered[0].service
        for other in {r.service for r in ordered[1:]} - {origin}:
            pairs[(origin, other)] += 1
    return dict(pairs)
