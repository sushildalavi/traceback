"""Freeze a live time window into a recorded snapshot file.

uv run python -m tracebackEngine.ingestion.freeze --lastMinutes 10 --out artifacts/frozen/incident.json.gz
uv run python -m tracebackEngine.ingestion.freeze --start 1796188000 --end 1796188600 --out frozen.json.gz
"""

from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path

from tracebackEngine.ingestion.composite import CompositeTelemetrySource
from tracebackEngine.ingestion.jaeger import JaegerSource
from tracebackEngine.ingestion.loki import LokiSource
from tracebackEngine.ingestion.prometheus import PrometheusSource
from tracebackEngine.ingestion.snapshot import captureSnapshot
from tracebackEngine.schemas import TimeWindow
from tracebackEngine.settings import Settings

LAB_CONFIG_URLS = {
    "gateway": "http://127.0.0.1:8080/config",
    "checkout": "http://127.0.0.1:8081/config",
    "inventory": "http://127.0.0.1:8082/config",
    "payment": "http://127.0.0.1:8083/config",
}


async def freeze(window: TimeWindow, out: Path, withLabConfigs: bool) -> str:
    settings = Settings()
    source = CompositeTelemetrySource(
        metrics=PrometheusSource(settings.prometheusUrl),
        traces=JaegerSource(settings.jaegerUrl),
        logs=LokiSource(settings.lokiUrl),
        configUrls=LAB_CONFIG_URLS if withLabConfigs else None,
    )
    try:
        snapshot = await captureSnapshot(source, window)
    finally:
        await source.aclose()
    snapshot.save(out)
    return (
        f"{len(snapshot.metrics)} metric series, {len(snapshot.spans)} spans, {len(snapshot.logs)} logs, "
        f"{len(snapshot.changeEvents)} change events, {len(snapshot.serviceConfigs)} service configs; "
        f"notes: {snapshot.notes or 'none'}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--start", type=float, help="epoch seconds")
    parser.add_argument("--end", type=float, help="epoch seconds")
    parser.add_argument("--lastMinutes", type=float, help="window ending now")
    parser.add_argument("--labConfigs", action="store_true", help="also read the lab services' /config views")
    args = parser.parse_args()
    if args.lastMinutes is not None:
        now = time.time()
        window = TimeWindow.fromEpoch(now - args.lastMinutes * 60, now)
    elif args.start is not None and args.end is not None:
        window = TimeWindow.fromEpoch(args.start, args.end)
    else:
        parser.error("give --lastMinutes or both --start and --end")
    print(asyncio.run(freeze(window, args.out, args.labConfigs)))


if __name__ == "__main__":
    main()
