from __future__ import annotations

import psutil

HARD_CAP_MB = 128


class Ballast:
    """Resident memory held on purpose; never larger than HARD_CAP_MB."""

    def __init__(self) -> None:
        self._block = bytearray()

    def set(self, megabytes: float) -> None:
        size = int(min(max(megabytes, 0), HARD_CAP_MB) * 1024 * 1024)
        self._block = bytearray(b"\x01") * size if size else bytearray()

    def release(self) -> None:
        self._block = bytearray()


def rssMb() -> float:
    return psutil.Process().memory_info().rss / (1024 * 1024)
