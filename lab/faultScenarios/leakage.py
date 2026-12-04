"""Leakage scan: telemetry must never reveal which scenario or fault produced it."""

from __future__ import annotations

import re

from lab.faultScenarios.groundTruth import GroundTruth
from lab.faultScenarios.scenarios import SCENARIOS

# Compound identifiers only: plain words such as "latency", "seed" or "unavailable" occur in ordinary
# messages and would make the scan meaningless.
KNOB_NAMES = (
    "dbConnectionLeak",
    "latencyJitterMs",
    "memoryHoldMb",
    "muteTelemetry",
    "exceptionRate",
    "failureRate",
    "TRACEBACK_ENABLE_LAB_CONTROLS",
    "faultScenarios",
    "groundTruth",
)
_GENERIC_FIELDS = {"seed", "workload"}
_RUN_ID = re.compile(r"\brun_[0-9a-f]{10}\b")


def _isCompound(name: str) -> bool:
    return any(c.isupper() for c in name[1:])


def forbiddenTerms() -> list[str]:
    terms = set(KNOB_NAMES) | set(SCENARIOS) | (set(GroundTruth.model_fields) - _GENERIC_FIELDS)
    for scenario in SCENARIOS.values():
        for rc in scenario.rootCauses:
            terms.update(t for t in (rc.faultType, rc.component) if _isCompound(t))
    return sorted(terms)


def scanText(text: str) -> list[str]:
    """Forbidden terms (and run ids) found in `text`; case-sensitive substring match."""
    found = [t for t in forbiddenTerms() if t in text]
    return found + _RUN_ID.findall(text)
