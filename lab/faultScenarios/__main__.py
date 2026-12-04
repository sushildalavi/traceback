"""python -m lab.faultScenarios  (binds 127.0.0.1 unless LAB_CONTROL_HOST is set, as in the container)."""

import os

import uvicorn

uvicorn.run(
    "lab.faultScenarios.app:app", host=os.environ.get("LAB_CONTROL_HOST", "127.0.0.1"), port=8090, log_level="warning"
)
