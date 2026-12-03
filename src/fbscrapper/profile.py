"""Profile header + About extraction -> Profile model.

Sources (see Decision Log #28-31):
  header      profile page JSON (already open): name, verified, bio, category,
              rounded counts, profile/cover photo ids + thumbnails
  public meta logged-out HTTP GET (no account): exact follower/talking-about counts, location
  about       ProfileCometAboutAppSectionQuery per directory_* section (clicked like a user)
  photos      photo viewer page: full-resolution profile and cover images
"""
from __future__ import annotations

import hashlib
import html as htmllib
import logging
import re
from pathlib import Path
from typing import Any

import httpx

from .gql import friendly_name, parse_graphql_body
from .models import AboutField, Count, Image, Profile
from .resolver import ProfileRef, _walk, confirm_profile, json_blobs

log = logging.getLogger(__name__)

ABOUT_QUERY = "ProfileCometAboutAppSectionQuery"
_MULT = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}


# ------------------------------------------------------------------ pure parsers
def parse_count(text: str | None) -> int | None:
    """'87K' -> 87000, '8.1M followers' -> 8100000, '8,057,298' -> 8057298, '1.234' (de) -> 1234."""
    if not text:
        return None
    m = re.search(r"(\d[\d,.\s  ]*)\s*([KkMmBb])?\b", text)
    if not m:
        return None
    num, suf = m.group(1).strip(), (m.group(2) or "").lower()
    num = re.sub(r"[\s  ]", "", num)
    if suf:
        return int(round(float(num.replace(",", ".")) * _MULT[suf]))
    # no suffix: separators are thousands separators ("8,057,298", "1.234")
    return int(re.sub(r"[,.]", "", num))


def _txt(v: Any) -> str | None:
    if isinstance(v, dict):
        return v.get("text")
    return v if isinstance(v, str) else None


def parse_header(blobs: list[Any], profile_id: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for b in blobs:
        for d in _walk(b):
            # profile + cover photo (only on the profile's own node)
            pp = d.get("profilePhoto")
            if isinstance(pp, dict) and pp.get("id") and "profile_photo" not in out:
                vi = pp.get("viewer_image") or {}
                large = d.get("profilePicLarge") or {}
                out["profile_photo"] = Image(photo_id=pp["id"], width=vi.get("width"),
                                             height=vi.get("height"), thumbnail_url=large.get("uri"))
            cp = d.get("cover_photo")
            if isinstance(cp, dict) and isinstance(cp.get("photo"), dict) and "cover_photo" not in out:
                ph = cp["photo"]
                if ph.get("id"):
                    out["cover_photo"] = Image(photo_id=ph["id"],
                                               thumbnail_url=(ph.get("image") or {}).get("uri"))
            if "show_verified_badge_on_profile" in d and "is_verified" not in out:
                out["is_verified"] = bool(d["show_verified_badge_on_profile"])
            psc = d.get("profile_social_context")
            if isinstance(psc, dict) and "social" not in out:
                texts = [t for t in (_txt(x.get("text")) for x in _walk(psc) if "text" in x) if t]
                out["social"] = list(dict.fromkeys(texts))
            pst = d.get("profile_status_text")
            if isinstance(pst, dict) and pst.get("text") and "bio" not in out:
                out["bio"] = pst["text"]
            if d.get("profile_field_type") == "category" and "category" not in out:
                out["category"] = _txt(d.get("short_title"))
    for t in out.pop("social", []):
        low = t.lower()
        for key in ("followers", "following", "likes", "friends"):
            if low.endswith(key) or f" {key}" in low:
                exact = not re.search(r"\d\s*[KkMmBb]\b", t)
                out.setdefault(key, Count(value=parse_count(t), text=t, exact=exact, source="header"))
    return out


_META_RE = re.compile(r'<meta name="description" content="([^"]*)"')


def parse_public_meta(html: str, name: str | None = None) -> dict[str, Any]:
    """'Johnny Valentine, Los Angeles. 8,057,298 followers · 688,433 talking about this. bio...'"""
    m = _META_RE.search(html)
    if not m:
        return {}
    desc = htmllib.unescape(m.group(1))
    out: dict[str, Any] = {"meta_description": desc}
    for key, pat in (("followers", r"([\d,.]+)\s+followers"),
                     ("talking_about", r"([\d,.]+)\s+talking about this"),
                     ("likes", r"([\d,.]+)\s+likes"),
                     ("following", r"([\d,.]+)\s+following")):
        mm = re.search(pat, desc)
        if mm:
            out[key] = Count(value=parse_count(mm.group(1)), text=mm.group(0), exact=True,
                             source="public_meta")
    head = desc.split(". ")[0]
    if name and head.startswith(name + ", "):
        out["location"] = head[len(name) + 2:]
    return out


def parse_about_objects(sections: list[tuple[str, list[Any]]]) -> list[AboutField]:
    """sections: (section_key, parsed JSON objects). Returns de-duplicated fields;
    the first section a field is seen in wins."""
    fields: list[AboutField] = []
    seen: set[tuple] = set()
    for section, objs in sections:
        for o in objs:
            for d in _walk(o):
                if d.get("__typename") != "ProfileField" and "field_type" not in d:
                    continue
                value = _txt(d.get("title"))
                if not value:
                    continue
                labels = [_txt(x.get("text")) for g in (d.get("list_item_groups") or [])
                          for x in (g.get("list_items") or []) if isinstance(x, dict)]
                f = AboutField(section=section, field_type=d.get("field_type"), value=value,
                               label=next((l for l in labels if l), None),
                               link_url=d.get("link_url") or None)
                key = (f.field_type, f.value)
                if key in seen:
                    continue
                seen.add(key)
                fields.append(f)
    return fields


def parse_about_bodies(bodies: list[tuple[str, str]]) -> list[AboutField]:
    """bodies: (section_key, raw GraphQL body)."""
    return parse_about_objects([(s, parse_graphql_body(b)) for s, b in bodies])


def photo_full_res(blobs: list[Any], photo_id: str) -> dict[str, Any] | None:
    best = None
    for b in blobs:
        for d in _walk(b):
            if d.get("id") != photo_id:
                continue
            img = d.get("image")
            if isinstance(img, dict) and img.get("uri") and img.get("width"):
                if not best or img["width"] > best["width"]:
                    best = {"url": img["uri"], "width": img["width"], "height": img.get("height")}
    return best


# ------------------------------------------------------------------ I/O helpers
PUBLIC_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "none",
}


def fetch_public_meta(url: str, user_agent: str, name: str | None) -> dict[str, Any]:
    """Logged-out GET (no cookies, no browser). Never touches the burner account."""
    try:
        r = httpx.get(url, headers={**PUBLIC_HEADERS, "User-Agent": user_agent},
                      follow_redirects=True, timeout=20)
        return parse_public_meta(r.text, name) if r.status_code == 200 else {}
    except httpx.HTTPError as e:
        log.warning("public meta fetch failed: %s", e)
        return {}


def download(url: str, dest: Path, user_agent: str) -> str:
    """Minimal image fetch (Phase 6 replaces this with the full downloader)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = httpx.get(url, headers={"User-Agent": user_agent}, follow_redirects=True, timeout=60)
    r.raise_for_status()
    dest.write_bytes(r.content)
    return hashlib.sha256(r.content).hexdigest()


# ------------------------------------------------------------------ live orchestration
def crawl_profile(ref: ProfileRef, sess, out_dir: Path, *, download_images: bool = True) -> Profile:
    warnings: list[str] = []
    # 1) header (the crawl lands on the profile page anyway; don't load it twice)
    on_profile = sess.page.url.rstrip("/") == ref.profile_url.rstrip("/")
    confirm_profile(ref, sess, navigate=not (ref.confirmed and on_profile))
    header = parse_header(json_blobs(sess.page.content()), ref.profile_id)
    ua = sess.page.evaluate("navigator.userAgent")

    # 2) exact counts from public meta (no account involved)
    meta = fetch_public_meta(ref.profile_url, ua, ref.name)
    if not meta:
        warnings.append("public meta unavailable: counts are rounded")

    # 3) About: open the tab, then click each directory section like a person.
    #    Each click waits for *its own* response (sync-API listeners can deliver late).
    sess.human.goto(ref.tab_url("about"))
    sess.check()
    current = re.search(r"(directory_[a-z_]+)", sess.page.url)
    sections_objs: list[tuple[str, list[Any]]] = [
        (current.group(1) if current else "directory_intro", json_blobs(sess.page.content()))]
    links = sess.page.evaluate("""() => [...new Set([...document.querySelectorAll('a[href*="directory_"]')]
                                     .map(a => a.href))]""")
    sections: list[str] = []
    is_about = lambda r: "/api/graphql" in r.url and friendly_name(r.request.post_data) == ABOUT_QUERY  # noqa: E731
    for href in links:
        m = re.search(r"(directory_[a-z_]+)", href)
        if not m or m.group(1) in sections:
            continue
        key = m.group(1)
        sections.append(key)
        try:
            sess.human.move_mouse()
            with sess.page.expect_response(is_about, timeout=15000) as info:
                sess.page.locator(f'a[href="{href}"]').first.click(timeout=8000)
            sections_objs.append((key, parse_graphql_body(info.value.text())))
        except Exception as e:  # noqa: BLE001
            # e.g. the section already shown on arrival fires no request; HTML covers it
            log.info("about section %s: no response (%s)", key, type(e).__name__)
        sess.human.pause()
        sess.check()
    about = parse_about_objects(sections_objs)
    if not about:
        warnings.append("no About fields found")

    # 4) full-resolution profile + cover photos via the photo viewer
    images: dict[str, Image] = {}
    for key in ("profile_photo", "cover_photo"):
        img: Image | None = header.get(key)
        if not img or not img.photo_id:
            continue
        sess.human.goto(f"https://www.facebook.com/photo/?fbid={img.photo_id}")
        sess.check()
        full = photo_full_res(json_blobs(sess.page.content()), img.photo_id)
        if full:
            img.url, img.width, img.height = full["url"], full["width"], full["height"]
        else:
            img.url = img.thumbnail_url
            warnings.append(f"{key}: full resolution not found, using thumbnail")
        if download_images and img.url:
            rel = Path("media") / key / f"{img.photo_id}.jpg"
            try:
                img.sha256 = download(img.url, out_dir / rel, ua)
                img.local_path = rel.as_posix()
            except httpx.HTTPError as e:
                warnings.append(f"{key}: download failed ({e})")
        images[key] = img

    def by_type(t: str) -> str | None:
        return next((f.value for f in about if f.field_type == t), None)

    return Profile(
        profile_id=ref.profile_id, vanity=ref.vanity, name=ref.name, url=ref.profile_url,
        is_verified=header.get("is_verified"),
        category=by_type("category") or header.get("category"),
        bio=by_type("bio") or header.get("bio"),
        location=meta.get("location"),
        followers=meta.get("followers") or header.get("followers"),
        following=meta.get("following") or header.get("following"),
        likes=meta.get("likes") or header.get("likes"),
        friends=header.get("friends"),
        talking_about=meta.get("talking_about"),
        profile_photo=images.get("profile_photo") or header.get("profile_photo"),
        cover_photo=images.get("cover_photo") or header.get("cover_photo"),
        about=about, about_sections_seen=sections, warnings=warnings,
    )
