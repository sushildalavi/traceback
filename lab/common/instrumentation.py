"""Tracing, metrics, error envelope and request logging shared by the four services."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from opentelemetry import trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from prometheus_client.core import REGISTRY
from starlette.exceptions import HTTPException as StarletteHttpException

from lab.common.runtime import RuntimeState
from lab.common.structuredLog import configureLogging, logEvent

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)

serverRequests = Counter("http_server_requests_total", "Inbound requests", ["method", "route", "status"])
serverLatency = Histogram(
    "http_server_request_duration_seconds", "Inbound request latency", ["method", "route"], buckets=BUCKETS
)
clientRequests = Counter("http_client_requests_total", "Outbound requests", ["peer", "status"])
clientLatency = Histogram("http_client_request_duration_seconds", "Outbound request latency", ["peer"], buckets=BUCKETS)

_QUIET_PATHS = ("/health", "/metrics", "/config", "/internal")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def currentTraceId() -> str | None:
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else None


def errorResponse(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message, "traceId": currentTraceId()}}
    )


class _GatedSpanProcessor(BatchSpanProcessor):
    """Drops spans at the moment they end while `muted()` is true (not at export time)."""

    def __init__(self, exporter: OTLPSpanExporter, muted: Callable[[], bool], **kwargs: Any):
        super().__init__(exporter, **kwargs)
        self._muted = muted

    def on_end(self, span: Any) -> None:
        if not self._muted():
            super().on_end(span)


class _GatedLogProcessor(BatchLogRecordProcessor):
    def __init__(self, exporter: OTLPLogExporter, muted: Callable[[], bool], **kwargs: Any):
        super().__init__(exporter, **kwargs)
        self._muted = muted

    def on_emit(self, log_record: Any) -> None:
        if not self._muted():
            super().on_emit(log_record)


def setupTelemetry(serviceName: str, state: RuntimeState) -> None:
    configureLogging(serviceName)
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint:
        return
    muted = lambda: bool(state.fault("muteTelemetry"))  # noqa: E731
    resource = Resource.create({"service.name": serviceName, "service.version": "1.0.0"})
    tracerProvider = TracerProvider(resource=resource)
    tracerProvider.add_span_processor(
        _GatedSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces"), muted, schedule_delay_millis=2000)
    )
    trace.set_tracer_provider(tracerProvider)
    loggerProvider = LoggerProvider(resource=resource)
    loggerProvider.add_log_record_processor(
        _GatedLogProcessor(OTLPLogExporter(endpoint=f"{endpoint}/v1/logs"), muted, schedule_delay_millis=2000)
    )
    set_logger_provider(loggerProvider)
    logging.getLogger("lab").addHandler(LoggingHandler(level=logging.INFO, logger_provider=loggerProvider))
    HTTPXClientInstrumentor().instrument()


def instrumentApp(app: FastAPI, serviceName: str) -> None:
    """Metrics endpoint, request logging, W3C-propagating server spans and structured errors."""
    FastAPIInstrumentor.instrument_app(
        app, excluded_urls="health,metrics,config,internal", exclude_spans=["receive", "send"]
    )

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)

    @app.middleware("http")
    async def observe(request: Request, call_next):  # noqa: ANN001
        if request.url.path.startswith(_QUIET_PATHS):
            return await call_next(request)
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", "unmatched")
            elapsed = time.perf_counter() - started
            serverRequests.labels(request.method, route, str(status)).inc()
            serverLatency.labels(request.method, route).observe(elapsed)
            logEvent(
                logging.ERROR if status >= 500 else logging.INFO,
                "request completed",
                method=request.method,
                route=route,
                status=status,
                durationMs=round(elapsed * 1000, 1),
            )

    @app.exception_handler(ApiError)
    async def apiError(request: Request, exc: ApiError) -> JSONResponse:
        if exc.status >= 500:
            logEvent(logging.ERROR, exc.message, errorCode=exc.code)
        return errorResponse(exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"] if p != "body")
        return errorResponse(422, "invalid_request", f"{where}: {first['msg']}")

    @app.exception_handler(StarletteHttpException)
    async def httpError(request: Request, exc: StarletteHttpException) -> JSONResponse:
        return errorResponse(exc.status_code, "http_error", str(exc.detail))

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        logEvent(
            logging.ERROR,
            f"unhandled {type(exc).__name__}: {exc}",
            exceptionType=type(exc).__name__,
            stack=_stack(exc),
        )
        return errorResponse(500, "internal_error", "internal server error")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": serviceName}


def _stack(exc: BaseException) -> str:
    import traceback

    return "".join(traceback.format_exception(exc))[-1500:]


async def callPeer(
    client: httpx.AsyncClient, peer: str, method: str, url: str, *, timeoutSeconds: float, json: Any = None
) -> httpx.Response:
    """Outbound call with client metrics. Raises ApiError for transport failures."""
    started = time.perf_counter()
    try:
        response = await client.request(method, url, json=json, timeout=timeoutSeconds)
    except httpx.TimeoutException as exc:
        clientRequests.labels(peer, "timeout").inc()
        raise ApiError(504, f"{peer}_timeout", f"{peer} did not answer within {timeoutSeconds:g}s") from exc
    except httpx.HTTPError as exc:
        clientRequests.labels(peer, "error").inc()
        raise ApiError(502, f"{peer}_unreachable", f"cannot reach {peer} at {url}: {type(exc).__name__}") from exc
    finally:
        clientLatency.labels(peer).observe(time.perf_counter() - started)
    clientRequests.labels(peer, str(response.status_code)).inc()
    return response
