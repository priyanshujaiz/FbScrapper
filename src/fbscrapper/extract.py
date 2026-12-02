"""Shape-based extraction of feed items from FB GraphQL bodies and page HTML.

One connection walker serves every tab (posts / reels / videos / photos) and
works on both sources:
  - a connection object  {<key>: {"edges": [{node, cursor}], "page_info": {...}}}
  - @stream edges        {"label": "...<key>", "path": [..., <key>, "edges", i], "data": {node, cursor}}
  - @stream page_info    {"label": "...<key>$page_info", "path": [..., <key>], "data": {"page_info": ...}}
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator

from .models import (Comment, Media, PhotoItem, Post, Reactions, Reel, VideoItem,
                     VideoStreams)

# Stable FB reaction ids -> names (used when localized_name is absent)
REACTION_IDS = {
    "1635855486666999": "like", "1678524932434102": "love", "613557422527858": "care",
    "115940658764963": "haha", "478547315650144": "wow", "908563459236466": "sad",
    "444813342392137": "angry",
}

CONNECTIONS = {
    "posts": "timeline_list_feed_units",
    "reels": "aggregated_fb_shorts",
    "videos": "all_videos",
    "photos": "pageItems",
}


def _walk(o: Any) -> Iterator[dict]:
    stack = [o]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)


def _iso(ts: int | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def _txt(v: Any) -> str | None:
    if isinstance(v, dict):
        return v.get("text")
    return v if isinstance(v, str) else None


def _get(d: Any, *path: Any) -> Any:
    for p in path:
        if isinstance(d, dict):
            d = d.get(p)
        elif isinstance(d, list) and isinstance(p, int) and -len(d) <= p < len(d):
            d = d[p]
        else:
            return None
    return d


# ------------------------------------------------------------------ connections
@dataclass
class Page:
    nodes: list[dict] = field(default_factory=list)
    has_next_page: bool | None = None     # None = not seen in this batch
    end_cursor: str | None = None


def extract_connection(objs: list[Any], key: str) -> Page:
    page = Page()
    seen: set[int] = set()

    def add(node: Any) -> None:
        if isinstance(node, dict) and id(node) not in seen:
            seen.add(id(node))
            page.nodes.append(node)

    def set_info(pi: Any) -> None:
        if isinstance(pi, dict) and "has_next_page" in pi:
            # "false" anywhere wins: a later empty page can't un-end the feed
            if page.has_next_page is not False:
                page.has_next_page = bool(pi["has_next_page"])
            page.end_cursor = pi.get("end_cursor") or page.end_cursor

    for o in objs:
        for d in _walk(o):
            conn = d.get(key)
            if isinstance(conn, dict) and "edges" in conn:
                for e in conn.get("edges") or []:
                    # most edges are {node, cursor}; reel edges also carry a stub `node`
                    # next to the real {profile_reel_node: {node: Story}} -> keep the edge
                    if isinstance(e, dict) and "profile_reel_node" in e:
                        add(e)
                    else:
                        add(_get(e, "node"))
                set_info(conn.get("page_info"))
            path, data = d.get("path"), d.get("data")
            if isinstance(path, list) and key in path and isinstance(data, dict):
                if path[-2:-1] == ["edges"] and ("node" in data or "profile_reel_node" in data):
                    add(data["node"] if "node" in data else data)
                if "page_info" in data:
                    set_info(data["page_info"])
    return page


MAX_SHORT_SIDE = 1080      # decision #47: cap downloads at 1080p


def choose_representation(reps: list[dict], max_short_side: int = MAX_SHORT_SIDE) -> dict | None:
    """Best video rep whose short side is <= cap (largest area, then bitrate);
    if every rep is above the cap, the smallest one."""
    vids = [r for r in reps if str(r.get("mime_type", "")).startswith("video/") and r.get("base_url")]
    if not vids:
        return None
    area = lambda r: (r.get("width") or 0) * (r.get("height") or 0)          # noqa: E731
    short = lambda r: min(r.get("width") or 0, r.get("height") or 0)         # noqa: E731
    ok = [r for r in vids if short(r) <= max_short_side]
    if ok:
        return max(ok, key=lambda r: (area(r), r.get("bandwidth") or 0))
    return min(vids, key=lambda r: (area(r), r.get("bandwidth") or 0))


def dash_map(objs: list[Any], max_short_side: int = MAX_SHORT_SIDE) -> dict[str, VideoStreams]:
    """video_id -> chosen video + best audio stream, from anywhere (incl. extensions)."""
    out: dict[str, VideoStreams] = {}
    for o in objs:
        for d in _walk(o):
            vid, reps = d.get("video_id"), d.get("representations")
            if not vid or not isinstance(reps, list):
                continue
            pick = choose_representation(reps, max_short_side)
            if not pick:
                continue
            vids = [r for r in reps if str(r.get("mime_type", "")).startswith("video/")]
            best = max(vids, key=lambda r: (r.get("width") or 0) * (r.get("height") or 0))
            auds = [r for r in reps if str(r.get("mime_type", "")).startswith("audio/") and r.get("base_url")]
            aud = max(auds, key=lambda r: r.get("bandwidth") or 0) if auds else None
            cand = VideoStreams(video_url=pick["base_url"], video_width=pick.get("width"),
                                video_height=pick.get("height"), video_bandwidth=pick.get("bandwidth"),
                                video_codec=pick.get("codecs"), audio_url=aud["base_url"] if aud else None,
                                best_width=best.get("width"), best_height=best.get("height"))
            cur = out.get(str(vid))
            if not cur or (cand.best_width or 0) * (cand.best_height or 0) > (cur.best_width or 0) * (cur.best_height or 0):
                out[str(vid)] = cand
    return out


# ------------------------------------------------------------------ posts
def _feedback(node: dict) -> dict | None:
    for d in _walk(node.get("comet_sections") or node):
        r = d.get("comet_ufi_summary_and_actions_renderer")
        if isinstance(r, dict) and isinstance(r.get("feedback"), dict):
            return r["feedback"]
    return None


def _engagement(fb: dict) -> tuple[Reactions, int | None, int | None]:
    reactions, comments, shares = Reactions(), None, None
    stack = [fb]
    while stack:                                  # skip nested comment feedback
        d = stack.pop()
        if isinstance(d, list):
            stack.extend(d)
            continue
        if not isinstance(d, dict):
            continue
        rc = d.get("reaction_count")
        if isinstance(rc, dict) and isinstance(rc.get("count"), int):
            reactions.total = max(reactions.total or 0, rc["count"])
        sc = d.get("share_count")
        if isinstance(sc, dict) and isinstance(sc.get("count"), int):
            shares = sc["count"]
        tc = _get(d, "comments", "total_count")
        if isinstance(tc, int):
            comments = tc
        tr = d.get("top_reactions")
        if isinstance(tr, dict) and not reactions.by_type:
            for e in tr.get("edges") or []:
                rid = _get(e, "node", "id")
                name = (_get(e, "node", "localized_name") or REACTION_IDS.get(str(rid)) or str(rid)).lower()
                if isinstance(e.get("reaction_count"), int):
                    reactions.by_type[name] = e["reaction_count"]
        for k, v in d.items():
            if k not in ("interesting_top_level_comments", "top_reactions"):
                stack.append(v)
    if reactions.total is None and reactions.by_type:
        reactions.total = sum(reactions.by_type.values())
    return reactions, comments, shares


def _top_comments(node: dict, limit: int = 20) -> list[Comment]:
    out: list[Comment] = []
    for d in _walk(node):
        tl = d.get("interesting_top_level_comments")
        if not isinstance(tl, list):
            continue
        for c in tl[:limit]:
            cm = c.get("comment") or {}
            tr = _get(cm, "feedback", "reactors", "count") or _get(cm, "feedback", "reaction_count", "count")
            out.append(Comment(id=cm.get("id"), author_id=_get(cm, "author", "id"),
                               author_name=_get(cm, "author", "name"), text=_txt(cm.get("body")),
                               reactions=tr if isinstance(tr, int) else None))
        break
    return out


def _post_media(node: dict, dash: dict[str, VideoStreams]) -> list[Media]:
    media: dict[str, Media] = {}
    for att in node.get("attachments") or []:
        for d in _walk(att):
            t, mid = d.get("__typename"), d.get("id")
            if not mid or t not in ("Photo", "Video") or mid in media:
                continue
            if t == "Photo":
                img = d.get("photo_image") or d.get("image") or d.get("viewer_image") or {}
                if not img.get("uri"):
                    continue
                media[mid] = Media(type="photo", id=mid, url=img["uri"], width=img.get("width"),
                                   height=img.get("height"))
            else:
                dur = d.get("length_in_second") or ((d.get("playable_duration_in_ms") or 0) / 1000 or None)
                media[mid] = Media(type="video", id=mid, url=d.get("permalink_url") or d.get("url"),
                                   width=d.get("width"), height=d.get("height"), duration_s=dur,
                                   thumbnail_url=_get(d, "preferred_thumbnail", "image", "uri"),
                                   streams=dash.get(mid))
    # later passes may fill fields missing in the first occurrence
    for att in node.get("attachments") or []:
        for d in _walk(att):
            m = media.get(d.get("id"))
            if m and m.type == "video":
                m.width = m.width or d.get("width")
                m.height = m.height or d.get("height")
                m.duration_s = m.duration_s or d.get("length_in_second")
                m.thumbnail_url = m.thumbnail_url or _get(d, "preferred_thumbnail", "image", "uri")
                m.url = m.url or d.get("permalink_url")
    return list(media.values())


def parse_post(node: dict, dash: dict[str, VideoStreams], profile_id: str | None = None) -> Post | None:
    if node.get("__typename") != "Story":
        return None
    pid = node.get("post_id") or _get(node, "comet_sections", "content", "story", "post_id")
    if not pid:
        return None
    story = _get(node, "comet_sections", "content", "story") or node
    ctime = None
    for meta in _get(node, "comet_sections", "context_layout", "story", "comet_sections", "metadata") or []:
        ctime = ctime or _get(meta, "story", "creation_time")
    ctime = ctime or node.get("creation_time")
    actor = (story.get("actors") or node.get("actors") or [{}])[0]
    url = (_get(node, "comet_sections", "context_layout", "story", "comet_sections", "metadata", 0, "story", "url")
           or story.get("permalink_url") or story.get("url") or node.get("permalink_url"))
    text = _txt(story.get("message")) or _txt(node.get("message"))
    fb = _feedback(node)
    reactions, comments, shares = _engagement(fb) if fb else (Reactions(), None, None)
    attached = story.get("attached_story") or node.get("attached_story")
    return Post(
        post_id=str(pid), story_id=node.get("id"), url=url, created_time=ctime, created_at=_iso(ctime),
        author_id=actor.get("id"), author_name=actor.get("name"), text=text,
        media=_post_media(node, dash), reactions=reactions, comment_count=comments, share_count=shares,
        top_comments=_top_comments(node), is_reshare=bool(attached),
        shared_post_id=(attached or {}).get("post_id") if isinstance(attached, dict) else None,
    )


# ------------------------------------------------------------------ reels
def parse_reel(node: dict, dash: dict[str, VideoStreams]) -> Reel | None:
    story = _get(node, "profile_reel_node", "node") or node
    media = _get(story, "attachments", 0, "media") or _get(story, "video") or {}
    vid = media.get("id") or _get(story, "video", "id")
    if not vid:
        return None
    ctime = story.get("creation_time") or media.get("created_time")
    views = None
    reacts = None
    for d in _walk(node):
        views = views or d.get("play_count_reduced")
        ur = d.get("unified_reactors")
        if isinstance(ur, dict) and isinstance(ur.get("count"), int):
            reacts = ur["count"]
    dur = None
    for d in _walk(node):
        if d.get("length_in_second"):
            dur = d["length_in_second"]
            break
    return Reel(
        video_id=str(vid), post_id=story.get("post_id"),
        url=media.get("permalink_url") or f"https://www.facebook.com/reel/{vid}/",
        created_time=ctime, created_at=_iso(ctime), text=_txt(story.get("message")),
        duration_s=dur, width=media.get("width"), height=media.get("height"),
        thumbnail_url=_get(media, "preferred_thumbnail", "image", "uri"),
        view_count_text=views, reaction_count=reacts, streams=dash.get(str(vid)),
    )


# ------------------------------------------------------------------ videos tab
def parse_video(node: dict) -> VideoItem | None:
    v = _get(node, "channel_tab_thumbnail_renderer", "video") or node
    vid = v.get("id") or node.get("id")
    if not vid or node.get("__typename") not in (None, "Video"):
        return None
    ov = v.get("video_thumbnail_overlays_renderer", {}).get("video", {}) if isinstance(v.get("video_thumbnail_overlays_renderer"), dict) else {}
    ptime = v.get("publish_time")
    return VideoItem(
        video_id=str(vid), url=v.get("canonical_uri_with_fallback") or f"https://www.facebook.com/watch/?v={vid}",
        title=_txt(v.get("savable_title")), text=_txt(_get(v, "creation_story", "message")),
        created_time=ptime, created_at=_iso(ptime),
        duration_s=(ov.get("playable_duration_in_ms") or 0) / 1000 or ov.get("playable_duration"),
        thumbnail_url=_get(v, "image", "uri"), view_count=v.get("play_count"),
        post_view_count=v.get("post_play_count"),
        reaction_count=_get(v, "feedback", "reaction_count", "count"),
        story_id=_get(v, "creation_story", "id"),
    )


# ------------------------------------------------------------------ photos tab
def parse_photo(item: dict) -> PhotoItem | None:
    node = item.get("node") if isinstance(item.get("node"), dict) else item
    if node.get("__typename") != "Photo" or not node.get("id"):
        return None
    img = node.get("viewer_image") or item.get("image") or node.get("image") or {}
    return PhotoItem(photo_id=str(node["id"]), url=item.get("url") or node.get("url"),
                     image_url=img.get("uri"), width=img.get("width"), height=img.get("height"),
                     alt_text=node.get("accessibility_caption"))


def parse_items(tab: str, objs: list[Any], profile_id: str | None = None) -> tuple[list, Page]:
    page = extract_connection(objs, CONNECTIONS[tab])
    dash = dash_map(objs) if tab in ("posts", "reels") else {}
    out = []
    for n in page.nodes:
        if tab == "posts":
            item = parse_post(n, dash, profile_id)
        elif tab == "reels":
            item = parse_reel(n, dash)
        elif tab == "videos":
            item = parse_video(n)
        else:
            item = parse_photo(n)
        if item:
            out.append(item)
    return out, page
