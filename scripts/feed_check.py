"""Phase 4 live check: crawl tabs for a profile and join them.

  uv run python scripts/feed_check.py <profile url> [--tabs posts reels videos photos] [--max N]
"""
import argparse
import json
import logging
from pathlib import Path

from fbscrapper.browser import open_session
from fbscrapper.feeds import TABS, crawl_tab, join_tabs
from fbscrapper.resolver import confirm_profile, resolve

ap = argparse.ArgumentParser()
ap.add_argument("url")
ap.add_argument("--tabs", nargs="+", default=list(TABS))
ap.add_argument("--max", type=int, default=None)
ap.add_argument("--no-warmup", action="store_true")
a = ap.parse_args()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("feed_check")

with open_session() as sess:
    if not a.no_warmup:
        sess.human.warm_up()
    ref = confirm_profile(resolve(a.url, sess), sess)
    out = Path("output") / ref.folder_name
    results = [crawl_tab(sess, ref, t, out, max_items=a.max).to_dict() for t in a.tabs]
stats = join_tabs(out)
log.info("RESULTS %s", json.dumps(results))
log.info("JOIN %s", stats)
