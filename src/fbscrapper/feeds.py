"""Per-tab feed crawler: scroll like a person, capture the tab's GraphQL pages,
parse, de-duplicate, append to <tab>.jsonl, stop on has_next_page == false.

Phase 5 adds stall recovery + resume on top of crawl_tab's idle detection.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .extract import CONNECTIONS, parse_items
from .gql import GraphQLCollector, parse_graphql_body
from .models import utcnow
from .resolver import ProfileRef, json_blobs
from .storage import JsonlWriter, read_jsonl, rewrite_jsonl

log = logging.getLogger(__name__)

KEYS = {"posts": "post_id", "reels": "video_id", "videos": "video_id", "photos": "photo_id"}
TABS = ("posts", "reels", "videos", "photos")


@dataclass
class TabResult:
    tab: str
    status: str = "running"        # complete | stalled | limit | error
    items_total: int = 0
    items_new: int = 0
    pages: int = 0
    scrolls: int = 0
    reason: str | None = None
    started_at: str = field(default_factory=utcnow)
    finished_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class _BodyFilter(GraphQLCollector):
    """Keep any GraphQL body that contains this tab's connection key."""

    def __init__(self, page, key: str):
        self.key = f'"{key}"'
        super().__init__(page, names=None)

    def _on_response(self, resp) -> None:
        if "/api/graphql" not in resp.url:
            return
        try:
            body = resp.text()
        except Exception:
            return
        if self.key in body:
            self.items.append(("", body))


def crawl_tab(sess, ref: ProfileRef, tab: str, out_dir: Path, *,
              max_items: int | None = None, idle_scrolls: int = 8, check_every: int = 5) -> TabResult:
    res = TabResult(tab)
    writer = JsonlWriter(out_dir / f"{tab}.jsonl", KEYS[tab])
    col = _BodyFilter(sess.page, CONNECTIONS[tab])
    ended = False

    def process(objs: list[Any]) -> int:
        nonlocal ended
        items, page = parse_items(tab, objs, ref.profile_id)
        new = sum(writer.write(i.model_dump(mode="json")) for i in items)
        if page.has_next_page is False:
            ended = True
        return new

    try:
        sess.human.goto(ref.tab_url(tab))
        sess.check()
        res.items_new += process(json_blobs(sess.page.content()))   # first batch is server-rendered
        idle = 0
        while not ended:
            sess.human.scroll()
            res.scrolls += 1
            if res.scrolls % check_every == 0:
                sess.check()
            bodies = col.drain()
            new = sum(process(parse_graphql_body(b)) for _, b in bodies)
            res.pages += len(bodies)
            res.items_new += new
            idle = 0 if (bodies or new) else idle + 1
            if res.scrolls % 10 == 0:
                log.info("%s: %d items (%d pages, %d scrolls)", tab, writer.count, res.pages, res.scrolls)
            if max_items and writer.count >= max_items:
                res.status, res.reason = "limit", f"max_items={max_items}"
                break
            if idle >= idle_scrolls:
                res.status, res.reason = "stalled", f"no new data for {idle} scrolls"
                break
            if sess.limiter.break_due():
                sess.limiter.take_break()
        else:
            res.status = "complete"
        # pick up anything that arrived with the last scroll
        for _, b in col.drain():
            res.items_new += process(parse_graphql_body(b))
    finally:
        col.close()
        writer.close()
        res.items_total = writer.count
        res.finished_at = utcnow()
    log.info("%s: %s with %d items (%s)", tab, res.status, res.items_total, res.reason or "end of feed")
    return res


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
