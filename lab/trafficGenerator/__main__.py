"""CLI: python -m lab.trafficGenerator --url http://127.0.0.1:8080 --rps 8 --duration 60 --seed 1"""

from __future__ import annotations

import argparse
import asyncio

from lab.trafficGenerator.generator import TrafficGenerator


async def main() -> None:
    parser = argparse.ArgumentParser(description="Seeded order traffic for the laboratory.")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--rps", type=float, default=8.0)
    parser.add_argument("--duration", type=float, default=60.0)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--spike-multiplier", type=float, default=1.0)
    parser.add_argument("--spike-start", type=float, default=0.0, help="seconds after start")
    parser.add_argument("--spike-duration", type=float, default=0.0)
    args = parser.parse_args()
    generator = TrafficGenerator(args.url, rps=args.rps, seed=args.seed)

    async def spiker() -> None:
        await asyncio.sleep(args.spike_start)
        generator.multiplier = args.spike_multiplier
        await asyncio.sleep(args.spike_duration)
        generator.multiplier = 1.0

    spike = asyncio.create_task(spiker()) if args.spike_duration > 0 else None
    stats = await generator.run(args.duration)
    if spike:
        spike.cancel()
    print(stats.model_dump_json(indent=2))


asyncio.run(main())
