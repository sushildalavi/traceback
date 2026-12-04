"""Ground-truth labels for RCAEval cases. Imported by scorers only; engine runs never see these."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel


class CaseLabel(BaseModel):
    caseId: str
    rootCauseService: str
    faultType: str


def loadLabels(preparedDir: Path) -> dict[str, CaseLabel]:
    raw = json.loads((preparedDir / "labels.json").read_text())["cases"]
    return {
        caseId: CaseLabel(caseId=caseId, rootCauseService=v["rootCauseService"], faultType=v["faultType"])
        for caseId, v in raw.items()
    }
