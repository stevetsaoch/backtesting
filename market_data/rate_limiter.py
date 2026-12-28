from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from loguru import logger


class AlpacaRateLimiter:
    """Adaptive token-bucket + Alpaca X-RateLimit-* header pacer.

    - Token bucket eliminates wasted sleep when HTTP round-trip latency already
      consumes the refill interval, achieving ~95% of plan throughput smoothly.
    - Response hook inspects live ``X-RateLimit-Remaining`` and ``X-RateLimit-Reset``
      headers on every HTTP call (including internal alpaca-py pagination pages)
      and sleeps until reset when remaining quota drops to ``safety_buffer``.
    """

    def __init__(
        self,
        *,
        requests_per_minute: int = 190,
        burst: int = 10,
        safety_buffer: int = 5,
        monotonic_fn: Callable[[], float] = time.monotonic,
        wall_time_fn: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._rate = max(requests_per_minute, 1) / 60.0  # tokens per second
        self._capacity = float(max(burst, 1))
        self._tokens = self._capacity
        self._safety_buffer = max(safety_buffer, 0)
        self._monotonic = monotonic_fn
        self._wall_time = wall_time_fn
        self._sleep = sleep_fn
        self._last_refill = self._monotonic()
        self._pause_until = 0.0
        self._lock = threading.Lock()
        self._detected_limit: int | None = None
        self._session_attached = False

    @property
    def session_attached(self) -> bool:
        return self._session_attached

    def acquire(self, tokens: float = 1.0) -> float:
        """Acquire token(s), respecting shared pause_until and token bucket rate."""
        total_slept = 0.0
        while True:
            with self._lock:
                now_wall = self._wall_time()
                if self._pause_until > now_wall:
                    wait_seconds = self._pause_until - now_wall
                else:
                    now = self._monotonic()
                    elapsed = max(0.0, now - self._last_refill)
                    self._tokens = min(
                        self._capacity, self._tokens + elapsed * self._rate
                    )
                    self._last_refill = now

                    if self._tokens >= tokens:
                        self._tokens -= tokens
                        return total_slept

                    wait_seconds = (tokens - self._tokens) / self._rate

            self._sleep(wait_seconds)
            total_slept += wait_seconds

    def on_response(self, response: Any, *_args: Any, **_kwargs: Any) -> Any:
        """requests.Session response hook for Alpaca X-RateLimit-* headers."""
        headers = getattr(response, "headers", None)
        if not headers:
            return response

        limit_raw = headers.get("X-RateLimit-Limit") or headers.get("x-ratelimit-limit")
        rem_raw = headers.get("X-RateLimit-Remaining") or headers.get(
            "x-ratelimit-remaining"
        )
        reset_raw = headers.get("X-RateLimit-Reset") or headers.get("x-ratelimit-reset")

        if limit_raw is not None:
            try:
                limit_val = int(limit_raw)
                if self._detected_limit != limit_val:
                    self._detected_limit = limit_val
                    logger.info("Detected Alpaca X-RateLimit-Limit={}/min", limit_val)
            except ValueError:
                pass

        if rem_raw is None:
            return response

        try:
            remaining = int(rem_raw)
        except ValueError:
            return response

        if remaining <= self._safety_buffer:
            cushion_wait = max(2.0, (self._safety_buffer * 2 + 5) / self._rate)
            wait_s = cushion_wait
            if reset_raw is not None:
                try:
                    reset_delta = float(reset_raw) - self._wall_time() + 0.15
                    if reset_delta > 0:
                        wait_s = min(cushion_wait, reset_delta)
                except ValueError:
                    pass

            now_wall = self._wall_time()
            target_until = now_wall + wait_s
            should_log = False
            with self._lock:
                if target_until > self._pause_until + 0.5:
                    self._pause_until = target_until
                    self._tokens = 0.0
                    self._last_refill = self._monotonic()
                    should_log = True

            if should_log:
                logger.warning(
                    "Alpaca X-RateLimit-Remaining={} (<= buffer {}); pausing all workers for {:.2f}s",
                    remaining,
                    self._safety_buffer,
                    wait_s,
                )

        return response

    def attach_to_session(self, session: Any) -> None:
        """Pace every outgoing HTTP request (including internal pagination) and read headers."""
        hooks = getattr(session, "hooks", None)
        if isinstance(hooks, dict):
            resp_hooks = hooks.setdefault("response", [])
            if self.on_response not in resp_hooks:
                resp_hooks.append(self.on_response)

        orig_send = getattr(session, "send", None)
        if callable(orig_send) and not getattr(orig_send, "_alpaca_paced", False):
            limiter = self

            def _paced_send(*args: Any, **kwargs: Any) -> Any:
                limiter.acquire()
                return orig_send(*args, **kwargs)

            setattr(_paced_send, "_alpaca_paced", True)
            session.send = _paced_send
            self._session_attached = True
