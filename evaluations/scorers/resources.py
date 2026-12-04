"""CPU and RSS sampling for the evaluating process (the Ollama server is a separate process and not included)."""

from __future__ import annotations

import threading
import time

import psutil


class ResourceSampler:
    def __init__(self, intervalSeconds: float = 0.2):
        self._interval = intervalSeconds
        self._process = psutil.Process()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.peakRssMb = 0.0
        self.cpuSeconds = 0.0
        self.wallSeconds = 0.0

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.peakRssMb = max(self.peakRssMb, self._process.memory_info().rss / 1024**2)
            time.sleep(self._interval)

    def __enter__(self) -> ResourceSampler:
        times = self._process.cpu_times()
        self._cpu0 = times.user + times.system
        self._wall0 = time.perf_counter()
        self.peakRssMb = self._process.memory_info().rss / 1024**2
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        times = self._process.cpu_times()
        self.cpuSeconds = times.user + times.system - self._cpu0
        self.wallSeconds = time.perf_counter() - self._wall0
        self.peakRssMb = max(self.peakRssMb, self._process.memory_info().rss / 1024**2)
