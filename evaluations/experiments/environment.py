from __future__ import annotations

import hashlib
import platform
import subprocess
from pathlib import Path

import psutil


def hardwareInfo() -> dict[str, object]:
    chip = None
    if platform.system() == "Darwin":
        try:
            chip = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, check=True
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            chip = None
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "chip": chip,
        "cpuCountLogical": psutil.cpu_count(logical=True),
        "memoryGb": round(psutil.virtual_memory().total / 1024**3, 1),
        "python": platform.python_version(),
    }


def engineFingerprint() -> dict[str, object]:
    """Identifies the engine code a run used: git commit, whether the tree was dirty, and a content hash of
    every tracebackEngine source file (so uncommitted edits are visible)."""
    digest = hashlib.sha256()
    for path in sorted(Path("tracebackEngine").rglob("*.py")):
        digest.update(str(path).encode())
        digest.update(path.read_bytes())

    def git(*args: str) -> str | None:
        try:
            return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None

    status = git("status", "--porcelain", "--", "tracebackEngine")
    return {
        "gitCommit": git("rev-parse", "HEAD"),
        "engineTreeDirty": bool(status) if status is not None else None,
        "engineSourceSha256": digest.hexdigest()[:16],
    }
