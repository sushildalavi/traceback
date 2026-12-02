"""Deterministic claim checks. Citing an evidence ID is necessary but never sufficient."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from tracebackEngine.schemas import Claim, EvidenceRecord, VerificationVerdict

TIMESTAMP_TOLERANCE_SECONDS = 120.0
_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w])")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_TRIVIAL = {"0", "1", "2", "3"}


@dataclass
class DeterministicResult:
    verdict: VerificationVerdict | None  # None: structurally sound, needs semantic verification
    notes: list[str] = field(default_factory=list)
    records: list[EvidenceRecord] = field(default_factory=list)


def _numbersIn(text: str) -> set[float]:
    return {float(m) for m in _NUMBER.findall(text)}


def _recordNumbers(rec: EvidenceRecord) -> set[float]:
    values = _numbersIn(rec.observation)
    for v in rec.attributes.values():
        if isinstance(v, bool):
            continue
        if isinstance(v, int | float):
            values.add(float(v))
    if rec.anomalyScore is not None:
        values.add(float(rec.anomalyScore))
    return values


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(1e-9, 0.02 * max(abs(a), abs(b)))


def _numberSupported(n: float, available: set[float]) -> bool:
    return any(_close(n, v) or _close(n, v * 100) or _close(n * 100, v) for v in available)


def _parseTime(text: str) -> float | None:
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    return parsed.timestamp() if parsed.tzinfo else parsed.astimezone().timestamp()


def verifyDeterministic(
    claim: Claim, store: Mapping[str, EvidenceRecord], incidentId: str, knownServices: Collection[str]
) -> DeterministicResult:
    result = DeterministicResult(verdict=None)
    if not claim.evidenceIds:
        return DeterministicResult(VerificationVerdict.insufficient, ["claim cites no evidence"])
    missing = [e for e in claim.evidenceIds if e not in store]
    if missing:
        return DeterministicResult(
            VerificationVerdict.invalidCitation, [f"cited evidence does not exist: {', '.join(missing)}"]
        )
    records = [store[e] for e in claim.evidenceIds]
    result.records = records
    foreign = [r.evidenceId for r in records if r.incidentId != incidentId]
    if foreign:
        return DeterministicResult(
            VerificationVerdict.invalidCitation, [f"evidence belongs to a different incident: {', '.join(foreign)}"]
        )
    for r in records:
        broken = [d for d in r.provenance.derivedFrom if d not in store]
        if not r.sourceRef.locator or not r.provenance.collectedBy or broken:
            return DeterministicResult(
                VerificationVerdict.invalidCitation, [f"evidence {r.evidenceId} has incomplete provenance"]
            )

    problems: list[str] = []
    citedServices = {r.service for r in records}
    citedText = " ".join(r.observation for r in records)
    for service in sorted(knownServices):
        if re.search(rf"(?<![\w-]){re.escape(service)}(?![\w-])", claim.text) and service not in citedServices:
            if not re.search(rf"(?<![\w-]){re.escape(service)}(?![\w-])", citedText):
                problems.append(f"claim names service {service} but no cited evidence concerns it")

    anchors: list[tuple[float, float]] = []
    for r in records:
        if r.interval is not None:
            anchors.append((r.interval.startEpoch, r.interval.endEpoch))
        elif r.timestamp is not None:
            anchors.append((r.timestamp.timestamp(), r.timestamp.timestamp()))
    for raw in _ISO.findall(claim.text):
        t = _parseTime(raw)
        if (
            t is not None
            and anchors
            and not any(lo - TIMESTAMP_TOLERANCE_SECONDS <= t <= hi + TIMESTAMP_TOLERANCE_SECONDS for lo, hi in anchors)
        ):
            problems.append(f"timestamp {raw} is not covered by the cited evidence")

    available = set().union(*(_recordNumbers(r) for r in records))
    scrubbed = _ISO.sub(" ", claim.text)
    unmatched = [
        m for m in _NUMBER.findall(scrubbed) if m not in _TRIVIAL and not _numberSupported(float(m), available)
    ]
    if unmatched:
        problems.append(f"numbers not found in cited evidence: {', '.join(unmatched)}")

    if problems:
        result.verdict = VerificationVerdict.insufficient
        result.notes = problems
    return result
