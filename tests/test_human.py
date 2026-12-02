import random
import statistics

from fbscrapper.config import Settings
from fbscrapper.human import bezier_path, sample_pause, scroll_ticks


def test_pause_distribution_is_human_like():
    s, rng = Settings(), random.Random(42)
    xs = [sample_pause(rng, s) for _ in range(5000)]
    assert min(xs) >= s.scroll_pause_min and max(xs) <= s.scroll_pause_max
    assert 2.5 <= statistics.median(xs) <= 3.6           # centred near 3s
    long = sum(x >= s.read_pause_range[0] for x in xs) / len(xs)
    assert 0.04 <= long <= 0.11                           # occasional reading pauses
    assert statistics.stdev(xs) > 0.8                     # not a fixed rhythm


def test_scroll_ticks_ease_in_out():
    rng = random.Random(7)
    for _ in range(200):
        t = scroll_ticks(rng)
        assert 4 <= len(t) <= 8
        assert 350 <= sum(t) <= 1100
        mid = t[len(t) // 2]
        assert mid >= t[0] and mid >= t[-1]               # biggest in the middle


def test_bezier_path_ends_at_target_and_curves():
    rng = random.Random(3)
    pts = bezier_path(rng, (0, 0), (500, 300), 20)
    assert len(pts) == 20
    assert abs(pts[-1][0] - 500) < 1e-6 and abs(pts[-1][1] - 300) < 1e-6
    # not a straight line: some point deviates from the chord
    dev = max(abs(y - x * 300 / 500) for x, y in pts[:-1])
    assert dev > 1
