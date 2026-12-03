"""Human-like behaviour: pauses, eased multi-tick scrolling, curved mouse moves, warm-up."""
from __future__ import annotations

import logging
import math
import random
import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from .config import Settings
from .ratelimit import RateLimiter

log = logging.getLogger(__name__)


def sample_pause(rng: random.Random, s: Settings) -> float:
    """Seconds to wait between scrolls: log-normal around the median, plus
    occasional longer 'reading' pauses. Clamped to [min, max]."""
    if rng.random() < s.read_pause_prob:
        return rng.uniform(*s.read_pause_range)
    v = rng.lognormvariate(math.log(s.scroll_pause_median), s.scroll_pause_sigma)
    return min(max(v, s.scroll_pause_min), s.scroll_pause_max)


def scroll_ticks(rng: random.Random) -> list[int]:
    """Split one 'scroll gesture' into wheel ticks with ease-in/out sizes."""
    total = rng.randint(450, 1000)
    n = rng.randint(4, 8)
    weights = [math.sin(math.pi * (i + 0.5) / n) for i in range(n)]  # small-big-small
    scale = total / sum(weights)
    return [max(20, int(w * scale + rng.uniform(-15, 15))) for w in weights]


def bezier_path(rng: random.Random, start: tuple[float, float], end: tuple[float, float],
                steps: int) -> list[tuple[float, float]]:
    """Quadratic Bezier with a random control point: a gently curved mouse path."""
    (x0, y0), (x2, y2) = start, end
    cx = (x0 + x2) / 2 + rng.uniform(-120, 120)
    cy = (y0 + y2) / 2 + rng.uniform(-80, 80)
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)  # smoothstep easing
        x = (1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t ** 2 * x2
        y = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t ** 2 * y2
        pts.append((x, y))
    return pts


class Human:
    def __init__(self, page: Page, settings: Settings, limiter: RateLimiter,
                 rng: random.Random | None = None):
        self.page = page
        self.s = settings
        self.limiter = limiter
        self.rng = rng or random.Random()
        vp = page.viewport_size  # None when using a real window (no_viewport=True)
        if vp is None:
            try:
                vp = page.evaluate("({width: innerWidth, height: innerHeight})")
            except Exception:
                vp = {"width": 1366, "height": 768}
        self.w, self.h = vp["width"], vp["height"]
        self.mouse = (self.w / 2, self.h / 2)

    def sleep(self, secs: float) -> None:
        """Wait while still letting Playwright deliver events (unlike time.sleep)."""
        self.page.wait_for_timeout(secs * 1000)

    def pause(self) -> float:
        secs = sample_pause(self.rng, self.s)
        self.sleep(secs)
        return secs

    def move_mouse(self, to: tuple[float, float] | None = None) -> None:
        if to is None:
            to = (self.rng.uniform(0.2, 0.8) * self.w, self.rng.uniform(0.25, 0.85) * self.h)
        for x, y in bezier_path(self.rng, self.mouse, to, self.rng.randint(15, 30)):
            self.page.mouse.move(x, y)
            time.sleep(self.rng.uniform(0.008, 0.025))
        self.mouse = to

    def scroll(self) -> None:
        """One scroll gesture (rate-limited), followed by a human pause."""
        self.limiter.before_scroll()
        if self.rng.random() < 0.15:
            self.move_mouse()
        for dy in scroll_ticks(self.rng):
            self.page.mouse.wheel(0, dy)
            time.sleep(self.rng.uniform(0.03, 0.12))
        if self.rng.random() < 0.08:  # glance back up
            self.sleep(self.rng.uniform(0.4, 1.0))
            self.page.mouse.wheel(0, -self.rng.randint(120, 350))
        self.pause()

    def goto(self, url: str, *, retries: int = 2, timeout_ms: int = 45_000) -> None:
        """Rate-limited navigation; transient timeouts/network errors are retried with backoff."""
        for attempt in range(retries + 1):
            self.limiter.before_navigation()
            log.info("goto %s", url)
            try:
                self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                break
            except (PlaywrightTimeoutError, PlaywrightError) as e:
                if attempt == retries:
                    raise
                wait = 20 * (attempt + 1) + self.rng.uniform(0, 10)
                log.warning("navigation failed (%s); retrying in %.0fs", type(e).__name__, wait)
                self.sleep(wait)
        self.sleep(self.rng.uniform(2.5, 5.0))  # let the page settle like a person would

    def warm_up(self) -> None:
        """Browse the home feed briefly before heading to a target profile."""
        self.goto("https://www.facebook.com/")
        end = time.monotonic() + self.rng.uniform(*self.s.warmup_seconds_range)
        while time.monotonic() < end:
            self.scroll()
