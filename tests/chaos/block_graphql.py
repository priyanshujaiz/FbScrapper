"""Chaos test: abort ALL GraphQL traffic for N seconds mid-crawl; the crawl must
recover on its own (stall ladder) and still reach its target.

  uv run python tests/chaos/block_graphql.py <profile url> --out output_chaos3 \
      --max 60 --block-after 12 --block-seconds 60
"""
import argparse
import logging
import sys
import time

from fbscrapper import cli
from fbscrapper.human import Human

ap = argparse.ArgumentParser()
ap.add_argument("url")
ap.add_argument("--out", default="output_chaos3")
ap.add_argument("--max", type=int, default=60)
ap.add_argument("--block-after", type=int, default=12, help="human pauses before the outage starts")
ap.add_argument("--block-seconds", type=float, default=60)
a = ap.parse_args()
log = logging.getLogger("chaos")

st = {"pauses": 0, "since": None, "done": False}
_orig_pause = Human.pause


def _abort(route):
    route.abort()


def chaos_pause(self):
    st["pauses"] += 1
    if not st["done"] and st["since"] is None and st["pauses"] >= a.block_after:
        self.page.route("**/api/graphql/**", _abort)
        st["since"] = time.monotonic()
        log.warning("CHAOS: GraphQL blocked")
    if st["since"] is not None and not st["done"] and time.monotonic() - st["since"] >= a.block_seconds:
        self.page.unroute("**/api/graphql/**", _abort)
        st["done"] = True
        log.warning("CHAOS: GraphQL restored after %.0fs", time.monotonic() - st["since"])
    return _orig_pause(self)


Human.pause = chaos_pause
sys.exit(cli.main(["crawl", a.url, "--tabs", "posts", "--skip-profile", "--no-warmup",
                   "--fresh", "--out", a.out, "--max", str(a.max)]))
