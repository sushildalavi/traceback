from __future__ import annotations

import os

import httpx
import pytest

pytestmark = pytest.mark.faultInjection

CONTROL_URL = os.environ.get("TRACEBACK_LAB_CONTROL_URL", "http://127.0.0.1:8090")


@pytest.fixture(scope="session")
def controlUrl() -> str:
    try:
        httpx.get(f"{CONTROL_URL}/health", timeout=3).raise_for_status()
    except httpx.HTTPError:
        pytest.skip("laboratory is not running (docker compose -f compose.lab.yaml --profile demo up -d)")
    return CONTROL_URL
