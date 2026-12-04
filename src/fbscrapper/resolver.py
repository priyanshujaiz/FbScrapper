"""Resolve any input URL to a canonical profile reference.

Step 1 (offline): parse_url() classifies the URL and pulls out ids/vanity.
Step 2 (online, only when needed):
  - video/reel links: open the video page, find the Video object whose id is the
    requested one and take its owner (the reel viewer preloads *other* reels, so
    "first owner on the page" is wrong);
  - share/short links: follow the redirect, then parse again;
  - profile links: no extra visit; confirm_profile() reads id/vanity/name from
    the profile page when the crawl opens it anyway.
The viewer's own id (c_user) is never accepted as a result.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

log = logging.getLogger(__name__)

FB_HOSTS = ("facebook.com", "fb.com", "fb.watch")
# First path segments that are FB features, not profile vanities.
RESERVED = {
    "watch", "reel", "reels", "share", "groups", "events", "marketplace", "gaming",
    "login", "login.php", "checkpoint", "hashtag", "pages", "photo", "photo.php",
    "story.php", "permalink.php", "video.php", "search", "friends", "messages",
    "notifications", "settings", "help", "privacy", "policies", "home.php",
    "bookmarks", "saved", "stories", "ads", "business", "people", "profile.php",
    "media", "live", "fundraisers", "l.php", "dialog", "plugins", "sharer",
}
VANITY_RE = re.compile(r"^[A-Za-z0-9.\-]{1,80}$")
TABS = {"posts": "", "reels": "reels_tab", "videos": "videos", "photos": "photos", "about": "about"}


class UnsupportedUrl(ValueError):
    pass


class ResolveError(RuntimeError):
    pass


class InputKind(str, Enum):
    PROFILE = "profile"
    VIDEO = "video"
    SHARE = "share"


@dataclass
class ParsedUrl:
    kind: InputKind
    url: str
    profile_id: str | None = None
    vanity: str | None = None
    video_id: str | None = None


@dataclass
class ProfileRef:
    input_url: str
    input_kind: InputKind
    profile_id: str | None = None
    vanity: str | None = None
    name: str | None = None
    source_video_id: str | None = None
    confirmed: bool = False           # True once read from a live page
    notes: list[str] = field(default_factory=list)

    @property
    def profile_url(self) -> str:
        if self.vanity:
            return f"https://www.facebook.com/{self.vanity}"
        if self.profile_id:
            return f"https://www.facebook.com/profile.php?id={self.profile_id}"
        raise ResolveError("profile has neither vanity nor id")

    def tab_url(self, tab: str) -> str:
        sk = TABS[tab]
        if not sk:
            return self.profile_url
        if self.vanity:
            return f"{self.profile_url}/{sk}"
        return f"{self.profile_url}&sk={sk}"

    @property
    def folder_name(self) -> str:
        if not self.profile_id:
            raise ResolveError("folder name needs a confirmed profile id")
        return f"{self.profile_id}_{self.vanity}" if self.vanity else self.profile_id

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["input_kind"] = self.input_kind.value
        d["profile_url"] = self.profile_url
        return d


# ---------------------------------------------------------------- step 1: offline
def parse_url(raw: str) -> ParsedUrl:
    url = raw.strip()
    if not re.match(r"^https?://", url):
        url = "https://" + url
    u = urlparse(url)
    host = (u.hostname or "").lower()
    if not any(host == h or host.endswith("." + h) for h in FB_HOSTS):
        raise UnsupportedUrl(f"not a Facebook URL: {raw}")
    q = parse_qs(u.query)
    parts = [p for p in u.path.split("/") if p]

    if host.endswith("fb.watch"):
        return ParsedUrl(InputKind.SHARE, url)
    if parts[:1] == ["share"] and len(parts) >= 2:
        return ParsedUrl(InputKind.SHARE, url)

    def video(vid: str, vanity: str | None = None) -> ParsedUrl:
        return ParsedUrl(InputKind.VIDEO, f"https://www.facebook.com/reel/{vid}"
                         if vanity is None else url, vanity=vanity, video_id=vid)

    if parts[:1] in (["reel"], ["reels"]) and len(parts) >= 2 and parts[1].isdigit():
        return video(parts[1])
    if parts[:1] in (["watch"], ["video.php"]) and q.get("v", [""])[0].isdigit():
        return ParsedUrl(InputKind.VIDEO, url, video_id=q["v"][0])
    if len(parts) >= 3 and parts[1] == "videos":
        vid = next((p for p in reversed(parts[2:]) if p.isdigit()), None)
        if vid:
            van = None if parts[0].isdigit() else parts[0]
            return ParsedUrl(InputKind.VIDEO, url, vanity=van,
                             profile_id=parts[0] if parts[0].isdigit() else None, video_id=vid)
    if parts[:1] == ["profile.php"] and q.get("id", [""])[0].isdigit():
        return ParsedUrl(InputKind.PROFILE, url, profile_id=q["id"][0])
    if parts[:1] == ["people"] and len(parts) >= 3 and parts[2].isdigit():
        return ParsedUrl(InputKind.PROFILE, url, profile_id=parts[2])
    if parts and parts[0].lower() not in RESERVED and VANITY_RE.match(parts[0]):
        if parts[0].isdigit():
            return ParsedUrl(InputKind.PROFILE, url, profile_id=parts[0])
        return ParsedUrl(InputKind.PROFILE, url, vanity=parts[0])
    # Fallback: feature pages that name a profile in the query string, e.g.
    # /friends/suggestions/?profile_id=<id>, /story.php?story_fbid=..&id=<owner id>
    pid = q.get("profile_id", [""])[0]
    if not pid.isdigit() and parts[:1] in (["story.php"], ["permalink.php"]):
        pid = q.get("id", [""])[0]
    if pid.isdigit():
        return ParsedUrl(InputKind.PROFILE, url, profile_id=pid)
    raise UnsupportedUrl(f"unrecognised Facebook URL: {raw}")


# ---------------------------------------------------------------- page data helpers
_BLOB_RE = re.compile(r'<script type="application/json"[^>]*>(.*?)</script>', re.S)


def json_blobs(html: str) -> list[Any]:
    out = []
    for b in _BLOB_RE.findall(html):
        try:
            out.append(json.loads(b))
        except ValueError:
            continue
    return out


def _walk(o: Any) -> Iterator[dict]:
    stack = [o]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)


def _entity_info(blobs: list[Any], eid: str) -> dict[str, str]:
    """Best-effort name/url/vanity for an entity id anywhere in the page data."""
    info: dict[str, str] = {}
    for b in blobs:
        for d in _walk(b):
            if d.get("id") != eid:
                continue
            for k in ("name", "url", "vanity"):
                if isinstance(d.get(k), str) and d[k] and k not in info:
                    info[k] = d[k]
    if "vanity" not in info and "url" in info:
        try:
            p = parse_url(info["url"])
            if p.kind is InputKind.PROFILE and p.vanity:
                info["vanity"] = p.vanity
        except UnsupportedUrl:
            pass
    return info


def owner_of_video(blobs: list[Any], video_id: str, viewer_id: str | None) -> dict[str, str]:
    for b in blobs:
        for d in _walk(b):
            if d.get("__typename") == "Video" and d.get("id") == video_id:
                own = d.get("owner") or d.get("video_owner")
                if isinstance(own, dict) and own.get("id") and own["id"] != viewer_id:
                    info = _entity_info(blobs, own["id"])
                    for k in ("name", "url"):
                        if own.get(k):
                            info.setdefault(k, own[k])
                    return {"id": own["id"], **info}
    raise ResolveError(f"owner of video {video_id} not found on page")


_PROFILE_ID_KEYS = ("selectedID", "owning_profile_id")


def profile_from_page(blobs: list[Any], viewer_id: str | None,
                      expect_id: str | None = None, expect_vanity: str | None = None) -> dict[str, str]:
    counts: dict[str, int] = {}
    for b in blobs:
        for d in _walk(b):
            for k in _PROFILE_ID_KEYS:
                v = d.get(k)
                if isinstance(v, str) and v.isdigit() and v != viewer_id:
                    counts[v] = counts.get(v, 0) + 1
    if expect_id:
        if expect_id not in counts:
            raise ResolveError(f"profile id {expect_id} not found on page")
        pid = expect_id
    elif counts:
        pid = max(counts, key=counts.get)
    else:
        raise ResolveError("no profile id on page")
    info = _entity_info(blobs, pid)
    if expect_vanity and info.get("vanity", "").lower() != expect_vanity.lower():
        # vanity on page differs (e.g. case) - trust the page if present
        info.setdefault("vanity", expect_vanity)
    return {"id": pid, **info}


# ---------------------------------------------------------------- step 2: online
def _viewer_id(sess) -> str | None:
    return next((c["value"] for c in sess.ctx.cookies("https://www.facebook.com")
                 if c["name"] == "c_user"), None)


def confirm_profile(ref: ProfileRef, sess, *, navigate: bool = True) -> ProfileRef:
    """Fill id/vanity/name from the live profile page (the crawl visits it anyway)."""
    if navigate:
        sess.human.goto(ref.profile_url)
        sess.check()
    blobs = json_blobs(sess.page.content())
    info = profile_from_page(blobs, _viewer_id(sess), ref.profile_id, ref.vanity)
    ref.profile_id = info["id"]
    ref.vanity = ref.vanity or info.get("vanity")
    ref.name = info.get("name") or ref.name
    ref.confirmed = True
    return ref


def resolve(raw_url: str, sess=None) -> ProfileRef:
    p = parse_url(raw_url)
    if p.kind is InputKind.PROFILE:
        return ProfileRef(raw_url, p.kind, profile_id=p.profile_id, vanity=p.vanity)
    if sess is None:
        raise ResolveError(f"{p.kind.value} link needs a browser session to resolve")

    if p.kind is InputKind.SHARE:
        sess.human.goto(p.url)
        sess.check()
        final = parse_url(sess.page.url)
        if final.kind is InputKind.SHARE:
            raise ResolveError(f"share link did not redirect: {sess.page.url}")
        if final.kind is InputKind.PROFILE:
            ref = ProfileRef(raw_url, InputKind.SHARE, final.profile_id, final.vanity)
            return confirm_profile(ref, sess, navigate=False)
        p, navigated = final, True
    else:
        navigated = False

    if not navigated:
        sess.human.goto(p.url)
        sess.check()
    blobs = json_blobs(sess.page.content())
    own = owner_of_video(blobs, p.video_id, _viewer_id(sess))
    ref = ProfileRef(raw_url, InputKind.SHARE if navigated else InputKind.VIDEO,
                     profile_id=own["id"], vanity=own.get("vanity") or p.vanity,
                     name=own.get("name"), source_video_id=p.video_id)
    if p.vanity and own.get("vanity") and own["vanity"].lower() != p.vanity.lower():
        ref.notes.append(f"URL vanity {p.vanity} != owner vanity {own['vanity']}")
    log.info("video %s -> owner %s (%s)", p.video_id, ref.profile_id, ref.vanity)
    return ref
