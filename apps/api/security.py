from __future__ import annotations

import time
from collections import defaultdict

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

_EXEMPT_PREFIXES = ("/health", "/ready")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        response.headers.setdefault("Cache-Control", "no-store")
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Per-client token bucket. In-memory is deliberate: one API process, local deployment."""

    def __init__(self, app, requestsPerMinute: int = 600, mutatingPerMinute: int = 60):
        super().__init__(app)
        self.rates = {"read": requestsPerMinute / 60.0, "write": mutatingPerMinute / 60.0}
        self.capacity = {"read": float(requestsPerMinute) / 4, "write": float(mutatingPerMinute) / 4}
        self.buckets: dict[tuple[str, str], tuple[float, float]] = defaultdict(lambda: (0.0, 0.0))

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path.startswith(_EXEMPT_PREFIXES) or request.url.path.endswith("/events"):
            return await call_next(request)
        kind = "read" if request.method in ("GET", "HEAD", "OPTIONS") else "write"
        key = (request.client.host if request.client else "unknown", kind)
        now = time.monotonic()
        tokens, last = self.buckets[key]
        tokens = (
            self.capacity[kind] if last == 0.0 else min(self.capacity[kind], tokens + (now - last) * self.rates[kind])
        )
        if tokens < 1.0:
            self.buckets[key] = (tokens, now)
            return JSONResponse(
                {"error": {"code": "rateLimited", "message": "Too many requests", "details": None}},
                status_code=429,
                headers={"Retry-After": "1"},
            )
        self.buckets[key] = (tokens - 1.0, now)
        return await call_next(request)
