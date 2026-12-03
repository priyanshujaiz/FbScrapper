"""Per-tab feed crawler: scroll like a person, capture the tab's GraphQL pages,
parse, de-duplicate, append to <tab>.jsonl, stop on has_next_page == false.

Long feeds: the continuation cursor is checkpointed after every page (state.json);
stalls escalate nudge -> wait -> reload (+ cursor replay) -> incomplete; a restarted
crawl resumes from the saved cursor by replaying the page's own pagination request.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from .extract import CONNECTIONS, parse_items
from .gql import parse_graphql_body
from .replay import Template, replay
from .state import Action, CrawlState, StallDetector, StallPolicy, TabState
from .resolver import ProfileRef, json_blobs
from .storage import JsonlWriter, read_jsonl, rewrite_jsonl

log = logging.getLogger(__name__)

KEYS = {"posts": "post_id", "reels": "video_id", "videos": "video_id", "photos": "photo_id"}
TABS = ("posts", "reels", "videos", "photos")
EMPTY_TAB_SCROLLS = 4      # no connection in HTML and nothing after this many scrolls -> "empty"


class TabCapture:
    """Collect GraphQL bodies containing this tab's connection key, and remember the
    request that produced them as the replay template (fresh tokens each session)."""

    def __init__(self, page, key: str):
        self.page, self.key = page, f'"{key}"'
        self.items: list[str] = []
        self.template: Template | None = None
        page.on("response", self._on_response)

    def _on_response(self, resp) -> None:
        if "/api/graphql" not in resp.url:
            return
        try:
            body = resp.text()
        except Exception:
            return
        if self.key not in body:
            return
        self.items.append(body)
        if self.template is None:
            req = resp.request
            self.template = Template.from_request(req.post_data, req.headers)

    def drain(self) -> list[str]:
        out, self.items = self.items, []
        return out

    def close(self) -> None:
        self.page.remove_listener("response", self._on_response)


def crawl_tab(sess, ref: ProfileRef, tab: str, out_dir: Path, state: CrawlState, *,
              max_items: int | None = None, max_minutes: float | None = None,
              policy: StallPolicy | None = None,
              check_every: int = 5, template_scrolls: int = 6) -> TabState:
    """Crawl one tab to the end, resuming from the checkpoint if there is one.

    scroll mode : scroll like a person, capture the page's own requests (default)
    cursor mode : replay the page's pagination request with the saved cursor; used to
                  resume after a crash/restart and after a stall reload
    """
    ts = state.tab(tab)
    if ts.status == "complete":
        log.info("%s: already complete (%d items), skipping", tab, ts.items)
        return ts
    ts.runs += 1
    ts.status, ts.reason = "running", None
    writer = JsonlWriter(out_dir / f"{tab}.jsonl", KEYS[tab])
    cap = TabCapture(sess.page, CONNECTIONS[tab])
    det = StallDetector(policy, time.monotonic())
    started = time.monotonic()
    ended = False

    def process(objs: list[Any], *, move_cursor: bool) -> int:
        nonlocal ended
        items, page = parse_items(tab, objs, ref.profile_id)
        new = sum(writer.write(i.model_dump(mode="json")) for i in items)
        if move_cursor and page.end_cursor:
            ts.end_cursor = page.end_cursor
        if page.has_next_page is False:
            ended = True
        return new

    def checkpoint() -> None:
        ts.items = writer.count
        state.save()

    html_has_conn = False

    def open_tab() -> None:
        nonlocal html_has_conn
        sess.human.goto(ref.tab_url(tab))
        sess.check()
        html = sess.page.content()
        html_has_conn = f'"{CONNECTIONS[tab]}"' in html
        process(json_blobs(html), move_cursor=ts.end_cursor is None)

    def ensure_template() -> bool:
        """Scroll until the page makes its own pagination request (gives fresh tokens)."""
        for _ in range(template_scrolls):
            if cap.template is not None or ended:
                break
            sess.human.scroll()
            ts.scrolls += 1
            for b in cap.drain():   # natural early pages: keep items, don't move the cursor
                process(parse_graphql_body(b), move_cursor=False)
        return cap.template is not None

    try:
        open_tab()
        resuming = ts.end_cursor is not None and ts.runs > 1
        mode = "cursor" if resuming and ensure_template() else "scroll"
        if resuming:
            log.info("%s: resuming at %d items via %s mode", tab, writer.count, mode)
        checkpoint()
        while not ended:
            if mode == "scroll":
                sess.human.scroll()
                ts.scrolls += 1
                bodies = cap.drain()
                new = sum(process(parse_graphql_body(b), move_cursor=True) for b in bodies)
                ts.pages += len(bodies)
                progressed = bool(bodies) or new > 0
            else:
                sess.limiter.before_scroll()                  # replays share the scroll budget
                sess.human.pause()
                if sess.human.rng.random() < 0.3:
                    sess.human.move_mouse()
                status, body = replay(sess.page, cap.template, ts.end_cursor)
                cap.drain()                                  # our own fetch shows up there too
                ok = status == 200 and CONNECTIONS[tab] in body
                new = process(parse_graphql_body(body), move_cursor=True) if ok else 0
                ts.replays += ok
                ts.pages += ok
                progressed = ok
                if not ok:
                    log.warning("%s: replay returned %s (%d bytes)", tab, status, len(body))
            if progressed:
                checkpoint()                                  # after every processed page
            if (ts.scrolls + ts.replays) % check_every == 0:
                sess.check()
            if (ts.scrolls + ts.replays) % 10 == 0:
                log.info("%s: %d items (%d pages, %s mode)", tab, writer.count, ts.pages, mode)
            if max_items and writer.count >= max_items:
                ts.status, ts.reason = "limit", f"max_items={max_items}"
                break
            if max_minutes and time.monotonic() - started >= max_minutes * 60:
                ts.status, ts.reason = "limit", f"time box of {max_minutes:g} min reached (resumable)"
                break

            if (writer.count == 0 and not html_has_conn and ts.pages == 0
                    and ts.scrolls >= EMPTY_TAB_SCROLLS):
                ts.status, ts.reason = "empty", "tab has no items or is not available for this profile"
                break

            action = det.observe(progressed, time.monotonic())
            if action is not Action.NONE:
                ts.recoveries[action.value] = ts.recoveries.get(action.value, 0) + 1
                if det.in_episode and ts.stalls < det.episodes:
                    ts.stalls = det.episodes
                log.warning("%s: stalled at %d items -> %s", tab, writer.count, action.value)
            if action is Action.NUDGE:
                sess.page.mouse.wheel(0, -sess.human.rng.randint(600, 1200))
                sess.human.pause()
                sess.page.mouse.wheel(0, sess.human.rng.randint(900, 1600))
            elif action is Action.WAIT:
                sess.human.sleep(det.wait_seconds())
            elif action is Action.RELOAD:
                cap.template = None
                open_tab()
                if ts.end_cursor and ensure_template():
                    mode = "cursor"
            elif action is Action.GIVE_UP:
                ts.status, ts.reason = "incomplete", f"stalled at {writer.count} items after all recovery tiers"
                break
            if sess.limiter.break_due():
                checkpoint()
                sess.limiter.take_break()
        else:
            ts.status = "complete"
        for b in cap.drain():
            process(parse_graphql_body(b), move_cursor=False)
    except Exception as e:
        ts.status = "incomplete"
        ts.reason = f"{type(e).__name__}: {e}"[:300]
        raise
    finally:
        cap.close()
        writer.close()
        checkpoint()
    log.info("%s: %s with %d items (%s)", tab, ts.status, ts.items, ts.reason or "end of feed")
    return ts


def join_tabs(out_dir: Path) -> dict[str, int]:
    """Cross-fill engagement between tabs (all joins by video id):
       posts.view_count  <- videos.view_count
       reels.view_count  <- videos.view_count
       reels.comment/share/reaction counts <- matching post"""
    posts = list(read_jsonl(out_dir / "posts.jsonl"))
    reels = list(read_jsonl(out_dir / "reels.jsonl"))
    videos = {v["video_id"]: v for v in read_jsonl(out_dir / "videos.jsonl")}
    post_by_video = {m["id"]: p for p in posts for m in p.get("media", []) if m.get("type") == "video"}
    stats = {"posts_with_views": 0, "reels_joined_to_post": 0, "reels_with_exact_views": 0}
    for p in posts:
        for m in p.get("media", []):
            v = videos.get(m["id"])
            if m.get("type") == "video" and v and v.get("view_count") is not None:
                p["view_count"] = v["view_count"]
                stats["posts_with_views"] += 1
                break
    for r in reels:
        p = post_by_video.get(r["video_id"])
        if p:
            r["comment_count"] = p.get("comment_count")
            r["share_count"] = p.get("share_count")
            r["reaction_count"] = r.get("reaction_count") or (p.get("reactions") or {}).get("total")
            r["post_id"] = r.get("post_id") or p.get("post_id")
            stats["reels_joined_to_post"] += 1
        v = videos.get(r["video_id"])
        if v and v.get("view_count") is not None:
            r["view_count"] = v["view_count"]
            stats["reels_with_exact_views"] += 1
    if posts:
        rewrite_jsonl(out_dir / "posts.jsonl", posts)
    if reels:
        rewrite_jsonl(out_dir / "reels.jsonl", reels)
    stats["reels_without_post"] = len(reels) - stats["reels_joined_to_post"]
    return stats
