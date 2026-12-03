"""Command line entry point.

  uv run python -m fbscrapper crawl <url> [<url> ...] [--file targets.txt]
        [--tabs posts reels videos photos] [--max N] [--fresh] [--skip-profile]
        [--no-warmup] [--no-media]
  uv run python -m fbscrapper media output/<folder> [...]     # (re)download media only

Crawls resume automatically from output/<folder>/state.json; --fresh starts over.
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import time
from pathlib import Path

from .browser import SessionExpired, open_session
from .config import Settings
from .detect import BlockedError
from .downloader import download_profile
from .feeds import TABS, crawl_tab, join_tabs
from .models import utcnow
from .profile import crawl_profile
from .ratelimit import BudgetExhausted
from .resolver import confirm_profile, resolve
from .state import CrawlState
from .storage import write_json_atomic

log = logging.getLogger("fbscrapper")


def crawl_one(sess, url: str, out_root: Path, a) -> dict:
    t0 = time.monotonic()
    ref = resolve(url, sess)
    if not ref.confirmed:
        confirm_profile(ref, sess)
    out = out_root / ref.folder_name
    if a.fresh and out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    state = CrawlState.load(out)
    state.profile = ref.to_dict()
    state.save()

    if not a.skip_profile and not (out / "profile.json").exists():
        prof = crawl_profile(ref, sess, out)
        write_json_atomic(out / "profile.json", json.loads(prof.model_dump_json()))
    for tab in a.tabs:
        try:
            crawl_tab(sess, ref, tab, out, state, max_items=a.max,
                      max_minutes=a.tab_minutes.get(tab))
        except (BlockedError, SessionExpired, BudgetExhausted):
            raise                                   # account-level: stop everything
        except Exception as e:  # noqa: BLE001      # tab-level: recorded in state, move on
            log.error("%s/%s failed: %s (state saved; re-run resumes it)", ref.folder_name, tab, e)
    summary = finalize(out, state, no_media=a.no_media, max_videos=a.max_videos,
                       input_url=url, source_video_id=ref.source_video_id,
                       duration_s=round(time.monotonic() - t0))
    log.info("DONE %s: %s", ref.folder_name,
             {k: f"{v['status']}:{v['items']}" for k, v in summary["tabs"].items()})
    return summary


def finalize(out: Path, state: CrawlState, *, no_media: bool = False, max_videos: int | None = None,
             input_url: str | None = None, source_video_id: str | None = None,
             duration_s: int | None = None, note: str | None = None) -> dict:
    """Join tabs, download media (right away: CDN URLs expire) and write summary.json."""
    joins = join_tabs(out)
    media = None if no_media else download_profile(out, max_videos=max_videos)
    summary = {
        "profile": {k: state.profile.get(k) for k in ("profile_id", "vanity", "name", "profile_url")},
        "input_url": input_url or state.profile.get("input_url"), "source_video_id": source_video_id,
        "tabs": {k: {"status": v.status, "items": v.items, "pages": v.pages, "replays": v.replays,
                     "stalls": v.stalls, "recoveries": v.recoveries, "runs": v.runs, "reason": v.reason}
                 for k, v in state.tabs.items()},
        "joins": joins, "media": media, "note": note, "finished_at": utcnow(), "duration_s": duration_s,
    }
    write_json_atomic(out / "summary.json", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fbscrapper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("crawl", help="crawl one or more profiles (profile or video URLs)")
    c.add_argument("urls", nargs="*")
    c.add_argument("--file", help="text file with one URL per line")
    c.add_argument("--tabs", nargs="+", default=list(TABS), choices=TABS)
    c.add_argument("--max", type=int, default=None, help="max items per tab (testing)")
    c.add_argument("--out", default="output")
    c.add_argument("--fresh", action="store_true", help="discard previous output/state")
    c.add_argument("--skip-profile", action="store_true")
    c.add_argument("--no-warmup", action="store_true")
    c.add_argument("--no-media", action="store_true", help="skip media downloads")
    c.add_argument("--tab-minutes", nargs="+", default=[], metavar="TAB=MIN",
                   help="wall-clock time box per tab, e.g. posts=260 reels=100 (resumable)")
    c.add_argument("--max-videos", type=int, default=None,
                   help="download only the newest N videos per profile (metadata/thumbnails for all)")
    f = sub.add_parser("finalize", help="close out a partially crawled folder without a browser: "
                                        "record why unfinished tabs stopped, join, download media, summarise")
    f.add_argument("folder")
    f.add_argument("--reason", required=True, help="why unfinished tabs were stopped (goes into state/summary)")
    f.add_argument("--max-videos", type=int, default=None)
    f.add_argument("--no-media", action="store_true")
    m = sub.add_parser("media", help="(re)download media for already-crawled profile folders")
    m.add_argument("folders", nargs="+")
    m.add_argument("--concurrency", type=int, default=4)
    m.add_argument("--max-videos", type=int, default=None)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if a.cmd == "crawl":
        try:
            a.tab_minutes = {k: float(v) for k, v in (x.split("=", 1) for x in a.tab_minutes)}
        except ValueError:
            ap.error("--tab-minutes expects TAB=MINUTES pairs")
    if a.cmd == "finalize":
        out = Path(a.folder)
        state = CrawlState.load(out)
        for tab in TABS:
            ts = state.tab(tab)
            if ts.status not in ("complete", "empty"):
                ts.status = "limit" if ts.items else "not_started"
                ts.reason = a.reason
        state.save()
        s = finalize(out, state, no_media=a.no_media, max_videos=a.max_videos, note=a.reason)
        log.info("FINALIZED %s: %s", out.name, {k: f"{v['status']}:{v['items']}" for k, v in s["tabs"].items()})
        return 0
    if a.cmd == "media":
        for f in a.folders:
            download_profile(Path(f), concurrency=a.concurrency, max_videos=a.max_videos)
        return 0

    urls = list(a.urls)
    if a.file:
        urls += [l.strip() for l in Path(a.file).read_text().splitlines() if l.strip() and not l.startswith("#")]
    if not urls:
        ap.error("no URLs given")
    out_root = Path(a.out)
    try:
        with open_session(Settings()) as sess:
            if not a.no_warmup:
                sess.human.warm_up()
            failed = []
            for i, url in enumerate(urls):
                try:
                    crawl_one(sess, url, out_root, a)
                except (BlockedError, SessionExpired, BudgetExhausted):
                    raise
                except Exception as e:  # noqa: BLE001
                    failed.append(url)
                    log.error("profile %s failed: %s: %s (re-run resumes it)", url, type(e).__name__, e)
                if i < len(urls) - 1:           # rest between profiles like a person would
                    sess.human.sleep(sess.human.rng.uniform(60, 180))
            if failed:
                log.warning("%d profile(s) need a re-run: %s", len(failed), failed)
                return 1
    except BlockedError as e:
        log.error("STOPPED by block signal: %s. State saved; do not resume until resolved.", e)
        return 2
    except SessionExpired as e:
        log.error("%s", e)
        return 3
    except BudgetExhausted as e:
        log.warning("%s. State saved; resume later with the same command.", e)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
