import random

import pytest

from fbscrapper.config import Settings
from fbscrapper.ratelimit import HOUR, BudgetExhausted, RateLimiter


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.slept = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.0, s)
        self.slept += max(0.0, s)


def make(**over):
    s = Settings(**over)
    clock = FakeClock()
    return RateLimiter(s, clock=clock, rng=random.Random(1)), clock, s


def test_navigation_gap_is_respected():
    rl, clock, s = make()
    times = []
    for _ in range(20):
        rl.before_navigation()
        times.append(clock.now())
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert min(gaps) >= s.nav_gap_range[0] - 1e-9


def test_hourly_navigation_cap_never_exceeded():
    rl, clock, _ = make(max_navigations_per_hour=10, nav_gap_range=(0.0, 0.0))
    times = []
    for _ in range(35):
        rl.before_navigation()
        times.append(clock.now())
    for i, t in enumerate(times):
        in_window = [x for x in times[: i + 1] if t - x < HOUR]
        assert len(in_window) <= 10


def test_hourly_scroll_cap_never_exceeded():
    rl, clock, _ = make(max_scrolls_per_hour=50)
    times = []
    for _ in range(160):
        rl.before_scroll()
        times.append(clock.now())
    for i, t in enumerate(times):
        assert len([x for x in times[: i + 1] if t - x < HOUR]) <= 50


def test_daily_cap_raises():
    rl, _, _ = make(max_scrolls_per_day=5, max_scrolls_per_hour=100)
    for _ in range(5):
        rl.before_scroll()
    with pytest.raises(BudgetExhausted):
        rl.before_scroll()


def test_daily_count_persists_across_restarts(tmp_path):
    f = tmp_path / "budget.json"
    s = Settings(max_scrolls_per_day=30)
    rl = RateLimiter(s, clock=FakeClock(), budget_file=f)
    for _ in range(30):
        rl.before_scroll()
    rl.close()
    rl2 = RateLimiter(s, clock=FakeClock(), budget_file=f)
    with pytest.raises(BudgetExhausted):
        rl2.before_scroll()


def test_break_rhythm():
    rl, clock, s = make()
    assert not rl.break_due()
    clock.t += s.session_minutes_range[1] * 60 + 1
    assert rl.break_due()
    secs = rl.take_break()
    assert s.break_minutes_range[0] * 60 <= secs <= s.break_minutes_range[1] * 60
    assert not rl.break_due()
