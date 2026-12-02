from __future__ import annotations

import math

import numpy as np
import ruptures as rpt


def detectChangePoints(values: np.ndarray, penaltyFactor: float = 3.0, minSize: int = 3) -> list[int]:
    """Indices where the mean level of a standardized series shifts (PELT, L2 cost).

    The penalty scales with log(n) so longer series do not accumulate spurious breakpoints.
    """
    n = int(values.size)
    if n < 2 * minSize:
        return []
    signal = np.clip(np.asarray(values, dtype=float), -50.0, 50.0).reshape(-1, 1)
    penalty = penaltyFactor * math.log(n) * max(float(np.var(signal)), 1.0)
    try:
        breakpoints = rpt.Pelt(model="l2", min_size=minSize, jump=1).fit(signal).predict(pen=penalty)
    except rpt.exceptions.BadSegmentationParameters:
        return []
    return [b for b in breakpoints if b < n]
