from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def freeMemoryGb() -> float | None:
    """Memory that can be claimed without swapping: free + reclaimable. None if undeterminable."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5, check=True).stdout
            page = int(out.split("page size of")[1].split("bytes")[0])
            pages = {}
            for line in out.splitlines()[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    digits = "".join(c for c in v if c.isdigit())
                    if digits:
                        pages[k.strip()] = int(digits)
            usable = sum(
                pages.get(k, 0) for k in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable")
            )
            return usable * page / 1024**3
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            for line in meminfo.read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024**2
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
    return None
