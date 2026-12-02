"""Pacing budget: navigation gaps, hourly/daily caps and session/break rhythm.

The clock is injectable so tests can simulate hours of activity instantly.
Daily counts persist in <session_dir>/budget.json so restarts don't reset them.
"""
from __future__ import annotations

import json
import logging
import random
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .config import Settings

log = logging.getLogger(__name__)
HOUR = 3600.0


class Clock(Protocol):
    def now(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...


class RealClock:
    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class BudgetExhausted(RuntimeError):
    """Daily action cap reached: stop for today."""


@dataclass
class _Window:
    """Sliding one-hour window of event timestamps."""
    limit: int
    events: deque[float] = field(default_factory=deque)

    def wait_needed(self, now: float) -> float:
        while self.events and now - self.events[0] >= HOUR:
            self.events.popleft()
        if len(self.events) < self.limit:
            return 0.0
        return HOUR - (now - self.events[0]) + 0.01

    def record(self, now: float) -> None:
        self.events.append(now)


class RateLimiter:
    def __init__(self, settings: Settings, clock: Clock | None = None,
                 rng: random.Random | None = None, budget_file: Path | None = None):
        self.s = settings
        self.clock = clock or RealClock()
        self.rng = rng or random.Random()
        self.nav_window = _Window(settings.max_navigations_per_hour)
        self.scroll_window = _Window(settings.max_scrolls_per_hour)
        self.last_nav: float | None = None
        self.budget_file = budget_file
        self._day, self._scrolls_today = self._load_budget()
        self._start_session()

    # ---- persistence of the daily counter ----
    def _today(self) -> str:
        return datetime.now().strftime("%Y-%m-%d")

    def _load_budget(self) -> tuple[str, int]:
        if self.budget_file and self.budget_file.exists():
            try:
                d = json.loads(self.budget_file.read_text())
                if d.get("day") == self._today():
                    return d["day"], int(d["scrolls"])
            except (ValueError, KeyError):
                pass
        return self._today(), 0

    def _save_budget(self) -> None:
        if not self.budget_file:
            return
        tmp = self.budget_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"day": self._day, "scrolls": self._scrolls_today}))
        tmp.replace(self.budget_file)

    # ---- session / break rhythm ----
    def _start_session(self) -> None:
        self.session_started = self.clock.now()
        self.session_length = self.rng.uniform(*self.s.session_minutes_range) * 60

    def break_due(self) -> bool:
        return self.clock.now() - self.session_started >= self.session_length

    def take_break(self) -> float:
        """Sleep for a break and start a fresh session window. Returns break seconds."""
        secs = self.rng.uniform(*self.s.break_minutes_range) * 60
        log.info("taking a break for %.1f min", secs / 60)
        self.clock.sleep(secs)
        self._start_session()
        return secs

    # ---- gates called before each action ----
    def before_navigation(self) -> float:
        """Block until a navigation is allowed. Returns seconds waited."""
        waited = 0.0
        if self.last_nav is not None:
            gap = self.rng.uniform(*self.s.nav_gap_range)
            remaining = gap - (self.clock.now() - self.last_nav)
            if remaining > 0:
                self.clock.sleep(remaining)
                waited += remaining
        w = self.nav_window.wait_needed(self.clock.now())
        if w:
            log.warning("hourly navigation cap reached; waiting %.0fs", w)
            self.clock.sleep(w)
            waited += w
        now = self.clock.now()
        self.nav_window.record(now)
        self.last_nav = now
        return waited

    def before_scroll(self) -> float:
        """Check scroll caps (does not add the human pause; human.py does that)."""
        if self._day != self._today():
            self._day, self._scrolls_today = self._today(), 0
        if self._scrolls_today >= self.s.max_scrolls_per_day:
            raise BudgetExhausted(f"daily scroll cap {self.s.max_scrolls_per_day} reached")
        waited = 0.0
        w = self.scroll_window.wait_needed(self.clock.now())
        if w:
            log.warning("hourly scroll cap reached; waiting %.0fs", w)
            self.clock.sleep(w)
            waited = w
        self.scroll_window.record(self.clock.now())
        self._scrolls_today += 1
        if self._scrolls_today % 25 == 0:
            self._save_budget()
        return waited

    def close(self) -> None:
        self._save_budget()
