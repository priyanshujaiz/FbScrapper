"""Media downloader: images, thumbnails and DASH videos -> media/, plus manifest.

- No cookies, no browser: CDN URLs are signed; downloads never touch the account.
- Files are addressed by media id (media/photos/<id>.jpg, media/videos/<id>.mp4,
  media/thumbnails/<id>.jpg), so an item seen in several tabs is fetched once.
- Async pool with retries + exponential backoff; 403/404/410 = expired, not retried.
- Videos: download video + audio streams to temp files, `ffmpeg -c copy` merge,
  ffprobe duration check; fallback to yt-dlp on the post/reel page URL.
- media/manifest.jsonl records every attempt; re-runs skip files already OK.
- apply_local_paths() writes local_path/thumbnail_path back into the JSONL records.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .models import utcnow
from .storage import read_jsonl, rewrite_jsonl

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
EXPIRED = {403, 404, 410}
CHUNK = 1 << 16


class Expired(Exception):
    pass


@dataclass
class Task:
    media_id: str
    kind: str                      # image | video | thumbnail
    dest: str                      # relative to the profile folder
    url: str | None = None
    audio_url: str | None = None
    page_url: str | None = None    # for the yt-dlp fallback
    duration_s: float | None = None
    width: int | None = None
    created_time: int | None = None    # for the newest-N video cap


@dataclass
class Result:
    media_id: str
    kind: str
    dest: str
    status: str                    # ok | expired | failed | skipped
    method: str | None = None      # http | ffmpeg | yt-dlp
    bytes: int | None = None
    sha256: str | None = None
    duration_s: float | None = None
    error: str | None = None
    at: str = field(default_factory=utcnow)


# ------------------------------------------------------------------ task collection
def collect_tasks(out_dir: Path, *, thumbnails: bool = True) -> list[Task]:
    tasks: dict[str, Task] = {}

    def add(t: Task) -> None:
        cur = tasks.get(t.dest)
        if cur is None:
            tasks[t.dest] = t
            return
        # merge: keep the richer source (bigger image / one that has streams)
        if t.kind == "image" and (t.width or 0) > (cur.width or 0):
            cur.url, cur.width = t.url, t.width
        if t.kind == "video":
            cur.created_time = max(cur.created_time or 0, t.created_time or 0) or None
            cur.url = cur.url or t.url
            cur.audio_url = cur.audio_url or t.audio_url
            cur.page_url = cur.page_url or t.page_url
            cur.duration_s = cur.duration_s or t.duration_s

    def video(vid, streams, page_url, duration, ctime=None):
        s = streams or {}
        add(Task(vid, "video", f"media/videos/{vid}.mp4", s.get("video_url"), s.get("audio_url"),
                 page_url, duration, created_time=ctime))

    def thumb(mid, url):
        if thumbnails and url:
            add(Task(mid, "thumbnail", f"media/thumbnails/{mid}.jpg", url))

    for p in read_jsonl(out_dir / "posts.jsonl"):
        for m in p.get("media", []):
            if m["type"] == "photo" and m.get("url"):
                add(Task(m["id"], "image", f"media/photos/{m['id']}.jpg", m["url"], width=m.get("width")))
            elif m["type"] == "video":
                video(m["id"], m.get("streams"), m.get("url") or p.get("url"), m.get("duration_s"),
                      p.get("created_time"))
                thumb(m["id"], m.get("thumbnail_url"))
    for r in read_jsonl(out_dir / "reels.jsonl"):
        video(r["video_id"], r.get("streams"), r.get("url"), r.get("duration_s"), r.get("created_time"))
        thumb(r["video_id"], r.get("thumbnail_url"))
    for v in read_jsonl(out_dir / "videos.jsonl"):
        video(v["video_id"], None, v.get("url"), v.get("duration_s"), v.get("created_time"))
        thumb(v["video_id"], v.get("thumbnail_url"))
    for ph in read_jsonl(out_dir / "photos.jsonl"):
        if ph.get("image_url"):
            add(Task(ph["photo_id"], "image", f"media/photos/{ph['photo_id']}.jpg", ph["image_url"],
                     width=ph.get("width")))
    return list(tasks.values())


# ------------------------------------------------------------------ helpers
def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_duration(p: Path) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", str(p)], capture_output=True, text=True, timeout=60)
        return float(out.stdout.strip())
    except (ValueError, subprocess.SubprocessError, OSError):
        return None


async def fetch_to(client: httpx.AsyncClient, url: str, dest: Path, *, retries: int = 3) -> int:
    """Stream url -> dest atomically. Raises Expired for 403/404/410."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    for attempt in range(retries + 1):
        try:
            async with client.stream("GET", url) as r:
                if r.status_code in EXPIRED:
                    raise Expired(f"HTTP {r.status_code}")
                r.raise_for_status()
                n = 0
                with tmp.open("wb") as f:
                    async for chunk in r.aiter_bytes(CHUNK):
                        f.write(chunk)
                        n += len(chunk)
            tmp.replace(dest)
            return n
        except Expired:
            tmp.unlink(missing_ok=True)
            raise
        except (httpx.HTTPError, OSError) as e:
            tmp.unlink(missing_ok=True)
            if attempt == retries:
                raise
            delay = 2 ** (attempt + 1) + random.uniform(0, 1)
            log.debug("retry %s in %.1fs (%s)", dest.name, delay, e)
            await asyncio.sleep(delay)
    raise RuntimeError("unreachable")


def ffmpeg_merge(video: Path, audio: Path | None, dest: Path) -> None:
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(video)]
    if audio:
        cmd += ["-i", str(audio)]
    cmd += ["-c", "copy", "-movflags", "+faststart", str(dest)]
    subprocess.run(cmd, check=True, capture_output=True, timeout=600)


def ytdlp_download(page_url: str, dest: Path, max_short_side: int = 1080) -> None:
    """Fallback for videos without (valid) stream URLs. Public pages only: no cookies."""
    import yt_dlp

    tmpl = str(dest.with_suffix("")) + ".%(ext)s"
    opts = {"outtmpl": tmpl, "quiet": True, "no_warnings": True, "noprogress": True,
            "format": f"bv*[height<={max_short_side}]+ba/bv*[width<={max_short_side}]+ba/b",
            "merge_output_format": "mp4", "retries": 3, "http_headers": {"User-Agent": UA}}
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([page_url])
    if not dest.exists():
        produced = list(dest.parent.glob(dest.stem + ".*"))
        if not produced:
            raise RuntimeError("yt-dlp produced no file")
        produced[0].replace(dest)


# ------------------------------------------------------------------ workers
async def _do_image(client, out_dir: Path, t: Task) -> Result:
    dest = out_dir / t.dest
    n = await fetch_to(client, t.url, dest)
    return Result(t.media_id, t.kind, t.dest, "ok", "http", n, sha256_file(dest))


async def _do_video(client, out_dir: Path, t: Task, tmp_dir: Path) -> Result:
    dest = out_dir / t.dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    err = None
    if t.url:
        v, a = tmp_dir / f"{t.media_id}.v.mp4", tmp_dir / f"{t.media_id}.a.mp4"
        try:
            await fetch_to(client, t.url, v)
            if t.audio_url:
                await fetch_to(client, t.audio_url, a)
            part = dest.with_name(dest.name + ".part.mp4")
            await asyncio.to_thread(ffmpeg_merge, v, a if t.audio_url else None, part)
            part.replace(dest)
            dur = probe_duration(dest)
            if t.duration_s and dur and abs(dur - t.duration_s) > max(2.0, 0.05 * t.duration_s):
                raise RuntimeError(f"duration mismatch {dur:.1f}s vs {t.duration_s:.1f}s")
            return Result(t.media_id, t.kind, t.dest, "ok", "ffmpeg", dest.stat().st_size,
                          sha256_file(dest), dur)
        except (Expired, httpx.HTTPError, subprocess.SubprocessError, RuntimeError, OSError) as e:
            err = f"{type(e).__name__}: {e}"[:200]
            dest.unlink(missing_ok=True)
        finally:
            v.unlink(missing_ok=True)
            a.unlink(missing_ok=True)
    if t.page_url:
        try:
            await asyncio.to_thread(ytdlp_download, t.page_url, dest)
            return Result(t.media_id, t.kind, t.dest, "ok", "yt-dlp", dest.stat().st_size,
                          sha256_file(dest), probe_duration(dest), error=err)
        except Exception as e:  # noqa: BLE001  (yt-dlp raises many types)
            err = f"{err + ' | ' if err else ''}yt-dlp: {type(e).__name__}: {e}"[:300]
    status = "expired" if err and "Expired" in err else "failed"
    return Result(t.media_id, t.kind, t.dest, status, error=err or "no stream URL and no page URL")


def load_manifest(out_dir: Path) -> dict[str, dict]:
    """dest -> latest manifest entry."""
    m: dict[str, dict] = {}
    for r in read_jsonl(out_dir / "media" / "manifest.jsonl"):
        m[r["dest"]] = r
    return m


async def download_all(out_dir: Path, tasks: list[Task], *, concurrency: int = 4,
                       video_concurrency: int = 3) -> list[Result]:
    manifest_path = out_dir / "media" / "manifest.jsonl"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    done = load_manifest(out_dir)
    tmp_dir = out_dir / "media" / ".tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    sem, vsem = asyncio.Semaphore(concurrency), asyncio.Semaphore(video_concurrency)
    results: list[Result] = []
    mf = manifest_path.open("a", encoding="utf-8")

    async def run(t: Task) -> None:
        prev = done.get(t.dest)
        if prev and prev.get("status") == "ok" and (out_dir / t.dest).exists():
            results.append(Result(t.media_id, t.kind, t.dest, "skipped", prev.get("method"),
                                  prev.get("bytes"), prev.get("sha256")))
            return
        # separate pools: videos waiting for a video slot must not hold image slots
        async with (vsem if t.kind == "video" else sem):
            try:
                if t.kind == "video":
                    res = await _do_video(client, out_dir, t, tmp_dir)
                else:
                    if not t.url:
                        res = Result(t.media_id, t.kind, t.dest, "failed", error="no URL")
                    else:
                        res = await _do_image(client, out_dir, t)
            except Expired as e:
                res = Result(t.media_id, t.kind, t.dest, "expired", error=str(e))
            except Exception as e:  # noqa: BLE001
                res = Result(t.media_id, t.kind, t.dest, "failed", error=f"{type(e).__name__}: {e}"[:200])
        results.append(res)
        mf.write(json.dumps(asdict(res)) + "\n")
        mf.flush()
        if res.status != "ok":
            log.warning("media %s %s: %s", res.kind, res.media_id, res.error)

    limits = httpx.Limits(max_connections=concurrency * 2)
    async with httpx.AsyncClient(headers={"User-Agent": UA}, follow_redirects=True,
                                 timeout=httpx.Timeout(60, connect=20), limits=limits) as client:
        await asyncio.gather(*(run(t) for t in tasks))
    mf.close()
    shutil.rmtree(tmp_dir, ignore_errors=True)
    return results


# ------------------------------------------------------------------ write-back
def apply_local_paths(out_dir: Path) -> dict[str, int]:
    ok = {d: r for d, r in load_manifest(out_dir).items() if r.get("status") == "ok" and (out_dir / d).exists()}

    def path(kind_dir: str, mid: str, ext: str) -> str | None:
        p = f"media/{kind_dir}/{mid}.{ext}"
        return p if p in ok else None

    stats = {"posts_media": 0, "reels": 0, "videos": 0, "photos": 0}
    posts = list(read_jsonl(out_dir / "posts.jsonl"))
    for p in posts:
        for m in p.get("media", []):
            if m["type"] == "photo":
                m["local_path"] = path("photos", m["id"], "jpg")
            else:
                m["local_path"] = path("videos", m["id"], "mp4")
                m["thumbnail_path"] = path("thumbnails", m["id"], "jpg")
            stats["posts_media"] += bool(m["local_path"])
    for name, key, kd, ext in (("reels", "video_id", "videos", "mp4"), ("videos", "video_id", "videos", "mp4"),
                               ("photos", "photo_id", "photos", "jpg")):
        rows = list(read_jsonl(out_dir / f"{name}.jsonl"))
        for r in rows:
            r["local_path"] = path(kd, r[key], ext)
            if name != "photos":
                r["thumbnail_path"] = path("thumbnails", r[key], "jpg")
            stats[name] += bool(r["local_path"])
        if rows:
            rewrite_jsonl(out_dir / f"{name}.jsonl", rows)
    if posts:
        rewrite_jsonl(out_dir / "posts.jsonl", posts)
    return stats


def cap_videos(tasks: list[Task], max_videos: int | None) -> tuple[list[Task], int]:
    """Keep only the newest `max_videos` video files (thumbnails/images untouched)."""
    if max_videos is None:
        return tasks, 0
    vids = sorted((t for t in tasks if t.kind == "video"), key=lambda t: t.created_time or 0, reverse=True)
    drop = {t.dest for t in vids[max_videos:]}
    return [t for t in tasks if t.dest not in drop], len(drop)


def download_profile(out_dir: Path, *, concurrency: int = 4, max_videos: int | None = None) -> dict[str, Any]:
    tasks, capped = cap_videos(collect_tasks(out_dir), max_videos)
    # Own thread + loop: Playwright's sync API already runs a loop on the main thread.
    with ThreadPoolExecutor(max_workers=1) as ex:
        results = ex.submit(lambda: asyncio.run(download_all(out_dir, tasks, concurrency=concurrency))).result()
    counts: dict[str, int] = {}
    for r in results:
        counts[f"{r.kind}:{r.status}"] = counts.get(f"{r.kind}:{r.status}", 0) + 1
    written = apply_local_paths(out_dir)
    total_bytes = sum((out_dir / d).stat().st_size for d, r in load_manifest(out_dir).items()
                      if r.get("status") == "ok" and (out_dir / d).exists())
    summary = {"tasks": len(tasks), "videos_not_downloaded_by_cap": capped, "max_videos": max_videos,
               "results": counts, "linked": written,
               "bytes_on_disk": total_bytes, "finished_at": utcnow()}
    log.info("media %s: %s", out_dir.name, summary)
    return summary
