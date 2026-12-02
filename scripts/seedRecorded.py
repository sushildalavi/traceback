"""Load recorded incident bundles (genuine completed investigations) so the UI works without the lab or an LLM."""

from __future__ import annotations

import asyncio

from scripts.recordedIncidents import BUNDLE_DIR, importBundles


def main() -> None:
    if not BUNDLE_DIR.is_dir():
        raise SystemExit(f"no recorded bundles in {BUNDLE_DIR}; export one with scripts.recordedIncidents")
    print(
        f"imported {asyncio.run(importBundles(BUNDLE_DIR))} recorded incident(s); they are labelled 'recorded' in the UI"
    )


if __name__ == "__main__":
    main()
