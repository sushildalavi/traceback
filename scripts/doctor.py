"""Environment check: `make doctor`. Reports what is missing instead of failing on the first problem."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys

import httpx

from tracebackEngine.inference.system import freeMemoryGb
from tracebackEngine.settings import InferenceSettings, Settings

OK, WARN, FAIL = "ok  ", "warn", "FAIL"
results: list[tuple[str, str, str]] = []


def report(level: str, name: str, detail: str) -> None:
    results.append((level, name, detail))
    print(f"[{level}] {name}: {detail}")


def checkTool(name: str, required: bool = True) -> None:
    path = shutil.which(name)
    report(OK if path else (FAIL if required else WARN), name, path or "not found on PATH")


def checkHttp(name: str, url: str, required: bool) -> bool:
    try:
        httpx.get(url, timeout=3).raise_for_status()
        report(OK, name, url)
        return True
    except Exception as exc:
        report(FAIL if required else WARN, name, f"{url} unreachable ({type(exc).__name__})")
        return False


def checkDatabase(url: str) -> None:
    from sqlalchemy import create_engine, text

    try:
        with create_engine(url).connect() as conn:
            conn.execute(text("select 1"))
        report(OK, "postgres", "connected")
    except Exception as exc:
        report(FAIL, "postgres", f"cannot connect ({type(exc).__name__}); run `make dev`")


def main() -> int:
    settings, inference = Settings(), InferenceSettings()
    report(OK, "platform", f"{platform.system()} {platform.machine()}, Python {platform.python_version()}")
    total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9
    free = freeMemoryGb()
    freeText = "free memory unknown" if free is None else f"{free:.1f} GB free"
    report(OK if total >= 15 else WARN, "memory", f"{total:.0f} GB total, {freeText} (7B model needs ~6 GB)")
    disk = shutil.disk_usage(".")
    report(OK if disk.free > 20e9 else WARN, "disk", f"{disk.free / 1e9:.0f} GB free")
    for tool in ("uv", "pnpm", "docker"):
        checkTool(tool)
    checkTool("ollama", required=False)
    if platform.machine() == "arm64" and shutil.which("ollama"):
        report(OK, "inference", "native Ollama on Apple Silicon (Metal), not containerised")
    if checkHttp("ollama", f"{inference.baseUrl}/api/tags", required=False):
        tags = httpx.get(f"{inference.baseUrl}/api/tags", timeout=3).json().get("models", [])
        names = {m["name"] for m in tags}
        report(
            OK if inference.model in names else FAIL,
            "model",
            f"{inference.model} {'installed' if inference.model in names else f'missing: ollama pull {inference.model}'}",
        )
    docker = subprocess.run(["docker", "info"], capture_output=True, text=True) if shutil.which("docker") else None
    report(
        OK if docker and docker.returncode == 0 else FAIL,
        "docker daemon",
        "running" if docker and docker.returncode == 0 else "not running (start Docker Desktop or Colima)",
    )
    checkDatabase(settings.databaseUrl)
    checkHttp("api", "http://localhost:8001/health", required=False)
    checkHttp("prometheus", f"{settings.prometheusUrl}/-/ready", required=False)
    checkHttp("jaeger", f"{settings.jaegerUrl}/", required=False)
    checkHttp("loki", f"{settings.lokiUrl}/ready", required=False)
    failures = [r for r in results if r[0] == FAIL]
    print(f"\n{len(failures)} failing, {sum(r[0] == WARN for r in results)} warnings")
    if not any(r[1] == "prometheus" and r[0] == OK for r in results):
        print("Lab telemetry is not running: use recorded-incident mode (`make seed-recorded`) or `make demo`.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
