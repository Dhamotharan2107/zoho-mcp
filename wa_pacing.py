"""Outbound pacing for the WhatsApp (WaGate) MCP endpoint.

WhatsApp bans numbers that send too many messages too fast, so every send goes
through :class:`Pacing` first. It enforces, in order:

  * a minimum gap between two sends (with jitter, so it never looks robotic),
  * a rolling per-minute and per-hour cap,
  * a cooldown pause after every N sends,
  * a daily cap that is never exceeded.

The limits are best-effort per serverless instance: Vercel may run several
instances, and each one keeps its own counters in memory. That is fine for
interactive agent use (one client, sequential calls). For a hard global limit
across instances, put the counters in Vercel KV/Upstash instead.

When the required wait is longer than ``WA_MAX_WAIT`` seconds, the send is not
attempted: the tool returns ``rate_limited`` with ``retry_after_seconds`` so the
agent can pause and retry instead of the Vercel function timing out mid-wait.

Environment variables
---------------------
  WA_MIN_INTERVAL    seconds between sends (default 6)
  WA_JITTER_PCT      random extra gap, percent of the interval (default 35)
  WA_MAX_PER_MINUTE  sends allowed in any 60s window (default 8)
  WA_MAX_PER_HOUR    sends allowed in any 3600s window (default 120)
  WA_DAILY_LIMIT     sends per UTC day (default 300)
  WA_COOLDOWN_EVERY  pause after this many sends, 0 disables (default 15)
  WA_COOLDOWN_SEC    length of that pause in seconds (default 45)
  WA_MAX_WAIT        longest a tool call may sleep before returning (default 25)
"""

import asyncio
import os
import random
import time
from collections import deque
from datetime import datetime, timedelta, timezone


class PacingError(Exception):
    """A send was refused because waiting would exceed the call's time budget."""

    def __init__(self, reason: str, retry_after: float, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.retry_after = max(1, int(round(retry_after)))
        self.detail = detail or reason


def _num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def _seconds_until_midnight(now: float) -> float:
    today = datetime.fromtimestamp(now, tz=timezone.utc)
    midnight = (today + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1.0, (midnight - today).total_seconds())


class Pacing:
    def __init__(self):
        self.min_interval = _num("WA_MIN_INTERVAL", 6)
        self.jitter_pct = _num("WA_JITTER_PCT", 35) / 100.0
        self.per_minute = int(_num("WA_MAX_PER_MINUTE", 8))
        self.per_hour = int(_num("WA_MAX_PER_HOUR", 120))
        self.daily = int(_num("WA_DAILY_LIMIT", 300))
        self.cooldown_every = int(_num("WA_COOLDOWN_EVERY", 15))
        self.cooldown_sec = _num("WA_COOLDOWN_SEC", 45)
        self.max_wait = _num("WA_MAX_WAIT", 25)

        self._lock = asyncio.Lock()
        self._minute = deque()
        self._hour = deque()
        self._day = None
        self._day_count = 0
        self._next_at = 0.0
        self._since_cooldown = 0
        self._cooling_until = 0.0
        self._last_send = None

    # ------------------------------------------------------------ helpers ---
    def _roll_day(self, now: float) -> None:
        today = datetime.fromtimestamp(now, tz=timezone.utc).date()
        if self._day != today:
            self._day = today
            self._day_count = 0

    def _prune(self, now: float) -> None:
        while self._minute and self._minute[0] <= now - 60:
            self._minute.popleft()
        while self._hour and self._hour[0] <= now - 3600:
            self._hour.popleft()

    def _plan(self, now: float):
        """Return (wait_seconds, reason). Raises PacingError when impossible."""
        self._roll_day(now)
        self._prune(now)

        if self.daily and self._day_count >= self.daily:
            raise PacingError(
                "daily_limit_reached",
                _seconds_until_midnight(now),
                f"daily cap of {self.daily} messages reached; resets at UTC midnight",
            )
        if self.per_hour and len(self._hour) >= self.per_hour:
            retry = self._hour[0] + 3600 - now
            raise PacingError(
                "hourly_limit_reached",
                retry,
                f"hourly cap of {self.per_hour} messages reached",
            )

        target, reason = 0.0, None
        if self.per_minute and len(self._minute) >= self.per_minute:
            target, reason = self._minute[0] + 60, "minute_limit"
        if self._next_at > target:
            target, reason = self._next_at, "interval"

        return max(0.0, target - now), reason

    def _record(self, now: float) -> None:
        gap = self.min_interval * (1 + random.uniform(0, self.jitter_pct))
        self._minute.append(now)
        self._hour.append(now)
        self._day_count += 1
        self._last_send = now
        self._next_at = now + gap
        self._since_cooldown += 1

    # -------------------------------------------------------------- public ---
    async def acquire(self) -> dict:
        """Wait until a send is allowed, then reserve the slot."""
        async with self._lock:
            started = time.time()
            cooled = 0.0
            if self.cooldown_every and self._since_cooldown >= self.cooldown_every:
                now = time.time()
                wait = max(0.0, self._cooling_until - now) if self._cooling_until else self.cooldown_sec
                if wait > self.max_wait:
                    raise PacingError(
                        "cooldown_pending",
                        wait,
                        f"a {int(wait)}s cooldown is due after {self._since_cooldown} sends",
                    )
                self._cooling_until = now + wait
                await asyncio.sleep(wait)
                cooled = round(wait, 1)
                self._since_cooldown = 0
                self._cooling_until = 0.0

            reason = None
            while True:
                now = time.time()
                wait, reason = self._plan(now)
                if wait <= 0:
                    self._record(now)
                    return {
                        "waited_seconds": round(now - started, 1),
                        "cooldown_seconds": cooled,
                        "paced_by": reason,
                        "sent_today": self._day_count,
                        "daily_limit": self.daily,
                    }
                if wait > self.max_wait:
                    raise PacingError(
                        "would_exceed_time_budget",
                        wait,
                        f"next send slot is {int(wait)}s away, above WA_MAX_WAIT={int(self.max_wait)}s",
                    )
                await asyncio.sleep(wait)

    def snapshot(self) -> dict:
        now = time.time()
        self._roll_day(now)
        self._prune(now)
        if self.cooldown_every and self._since_cooldown >= self.cooldown_every:
            pending = max(0.0, self._cooling_until - now) if self._cooling_until else self.cooldown_sec
            return {
                "ready": False,
                "blocked_by": "cooldown",
                "retry_after_seconds": max(0, int(round(pending))),
                "limits": self._limits(),
                "usage": self._usage(now),
            }
        wait, reason = 0.0, None
        try:
            wait, reason = self._plan(now)
        except PacingError as exc:
            return {
                "ready": False,
                "blocked_by": exc.reason,
                "retry_after_seconds": exc.retry_after,
                "limits": self._limits(),
                "usage": self._usage(now),
            }
        return {
            "ready": wait <= 0,
            "blocked_by": reason,
            "retry_after_seconds": max(0, int(round(wait))),
            "limits": self._limits(),
            "usage": self._usage(now),
        }

    def _limits(self) -> dict:
        return {
            "min_interval_seconds": self.min_interval,
            "jitter_percent": round(self.jitter_pct * 100),
            "max_per_minute": self.per_minute,
            "max_per_hour": self.per_hour,
            "daily_limit": self.daily,
            "cooldown_every": self.cooldown_every,
            "cooldown_seconds": self.cooldown_sec,
            "max_wait_seconds": self.max_wait,
        }

    def _usage(self, now: float) -> dict:
        return {
            "sent_today": self._day_count,
            "sent_last_minute": len(self._minute),
            "sent_last_hour": len(self._hour),
            "since_last_send_seconds": (
                None if self._last_send is None else round(now - self._last_send, 1)
            ),
            "until_next_slot_seconds": round(max(0.0, self._next_at - now), 1),
            "since_cooldown_counter": self._since_cooldown,
        }


pacing = Pacing()
