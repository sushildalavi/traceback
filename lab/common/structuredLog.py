"""JSON log lines carrying trace_id. The line itself is the log body, on stdout and over OTLP."""

from __future__ import annotations

import json
import logging
import sys
import time
from typing import Any

from opentelemetry import trace

_logger = logging.getLogger("lab")
_serviceName = "unconfigured"


def configureLogging(serviceName: str, extraHandlers: list[logging.Handler] | None = None) -> None:
    global _serviceName
    _serviceName = serviceName
    _logger.handlers.clear()
    _logger.setLevel(logging.INFO)
    _logger.propagate = False
    stdout = logging.StreamHandler(sys.stdout)
    stdout.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(stdout)
    for handler in extraHandlers or []:
        _logger.addHandler(handler)


def logEvent(level: int, message: str, **fields: Any) -> None:
    context = trace.get_current_span().get_span_context()
    line: dict[str, Any] = {"ts": round(time.time(), 6), "level": logging.getLevelName(level), "service": _serviceName}
    line["message"] = message
    if context.is_valid:
        line["trace_id"] = format(context.trace_id, "032x")
        line["span_id"] = format(context.span_id, "016x")
    line.update(fields)
    _logger.log(level, json.dumps(line, default=str))
