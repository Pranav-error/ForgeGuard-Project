"""Lightweight in-memory sliding-window rate limiter for auth routes.

Protects /auth/login and /auth/register against credential stuffing and abuse
without adding an external dependency. Per-process only -- swap for a shared
store (Redis) if running multiple worker processes behind a load balancer.
"""
import os
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

DEFAULT_AUTH_LIMIT = int(os.environ.get("FORGEGUARD_AUTH_RATE_LIMIT", "60"))


class RateLimiter:
    def __init__(self, max_requests: int = DEFAULT_AUTH_LIMIT, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def check(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            dq = self._hits[key]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - dq[0])))
                raise HTTPException(
                    status_code=429,
                    detail="too many requests; please try again later",
                    headers={"Retry-After": str(retry_after)},
                )
            dq.append(now)


login_limiter = RateLimiter()
register_limiter = RateLimiter()


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
