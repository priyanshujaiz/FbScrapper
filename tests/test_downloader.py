import asyncio
import subprocess
from pathlib import Path

import httpx
import pytest

from fbscrapper import downloader as dl
from fbscrapper.storage import read_jsonl, rewrite_jsonl

RealAsyncClient = httpx.AsyncClient


def make_clip(path: Path, seconds: int = 2, audio: bool = False) -> None:
    src = (["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac"] if audio else
           ["-f", "lavfi", "-i", f"testsrc=size=160x120:rate=10:duration={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p"])
    subprocess.run(["ffmpeg", "-v", "error", "-y", *src, str(path)], check=True)


@pytest.fixture
def clips(tmp_path):
    v, a = tmp_path / "v.mp4", tmp_path / "a.mp4"
    make_clip(v)
    make_clip(a, audio=True)
    return v.read_bytes(), a.read_bytes()


def mock_client(routes: dict[str, list]) -> httpx.AsyncClient:
    """routes: url -> list of (status, bytes) served in order (last one repeats)."""
    calls: dict[str, int] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        i = calls.get(url, 0)
        calls[url] = i + 1
        status, body = routes[url][min(i, len(routes[url]) - 1)]
        return httpx.Response(status, content=body)

    c = RealAsyncClient(transport=httpx.MockTransport(handler))
    c.calls = calls
    return c


def test_collect_tasks_dedups_across_tabs(tmp_path):
    rewrite_jsonl(tmp_path / "posts.jsonl", [{"post_id": "p", "url": "https://fb/p", "media": [
        {"type": "photo", "id": "ph1", "url": "https://cdn/small", "width": 100},
        {"type": "video", "id": "v1", "url": "https://fb/reel/v1", "duration_s": 2,
         "thumbnail_url": "https://cdn/t1", "streams": {"video_url": "https://cdn/v", "audio_url": "https://cdn/a"}}]}])
    rewrite_jsonl(tmp_path / "reels.jsonl", [{"video_id": "v1", "url": "https://fb/reel/v1", "streams": None}])
    rewrite_jsonl(tmp_path / "videos.jsonl", [{"video_id": "v1", "url": "https://fb/watch/v1"}])
    rewrite_jsonl(tmp_path / "photos.jsonl", [{"photo_id": "ph1", "image_url": "https://cdn/big", "width": 900}])
    tasks = {t.dest: t for t in dl.collect_tasks(tmp_path)}
    assert set(tasks) == {"media/photos/ph1.jpg", "media/videos/v1.mp4", "media/thumbnails/v1.jpg"}
    assert tasks["media/photos/ph1.jpg"].url == "https://cdn/big"          # larger image wins
    assert tasks["media/videos/v1.mp4"].url == "https://cdn/v"             # streams kept from posts


def test_fetch_retries_then_succeeds(tmp_path, monkeypatch):
    monkeypatch.setattr(dl.random, "uniform", lambda a, b: 0)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(dl.asyncio, "sleep", lambda s: real_sleep(0))
    c = mock_client({"https://cdn/x": [(500, b""), (502, b""), (200, b"data")]})
    n = asyncio.run(dl.fetch_to(c, "https://cdn/x", tmp_path / "x.jpg"))
    assert n == 4 and (tmp_path / "x.jpg").read_bytes() == b"data" and c.calls["https://cdn/x"] == 3
    assert not list(tmp_path.glob("*.part"))


def test_fetch_expired_is_not_retried(tmp_path):
    c = mock_client({"https://cdn/x": [(403, b"")]})
    with pytest.raises(dl.Expired):
        asyncio.run(dl.fetch_to(c, "https://cdn/x", tmp_path / "x.jpg"))
    assert c.calls["https://cdn/x"] == 1 and not (tmp_path / "x.jpg").exists()


def test_video_merge_and_duration_check(tmp_path, clips):
    vb, ab = clips
    c = mock_client({"https://cdn/v": [(200, vb)], "https://cdn/a": [(200, ab)]})
    t = dl.Task("v1", "video", "media/videos/v1.mp4", "https://cdn/v", "https://cdn/a", None, 2.0)
    (tmp_path / "tmp").mkdir()
    r = asyncio.run(dl._do_video(c, tmp_path, t, tmp_path / "tmp"))
    assert r.status == "ok" and r.method == "ffmpeg" and abs(r.duration_s - 2.0) < 0.3
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                          str(tmp_path / t.dest)], capture_output=True, text=True).stdout.split()
    assert sorted(out) == ["audio", "video"]
    assert not list((tmp_path / "tmp").iterdir())                     # temp streams cleaned up


def test_video_duration_mismatch_falls_back(tmp_path, clips, monkeypatch):
    vb, ab = clips
    called = {}
    def fake_ytdlp(url, dest, *a):
        called["url"] = url
        dest.write_bytes(vb)
    monkeypatch.setattr(dl, "ytdlp_download", fake_ytdlp)
    c = mock_client({"https://cdn/v": [(200, vb)], "https://cdn/a": [(200, ab)]})
    t = dl.Task("v1", "video", "media/videos/v1.mp4", "https://cdn/v", "https://cdn/a", "https://fb/reel/v1", 60.0)
    (tmp_path / "tmp").mkdir()
    r = asyncio.run(dl._do_video(c, tmp_path, t, tmp_path / "tmp"))
    assert called["url"] == "https://fb/reel/v1" and r.method == "yt-dlp" and "mismatch" in r.error


def test_rerun_skips_and_paths_written_back(tmp_path, monkeypatch):
    rewrite_jsonl(tmp_path / "photos.jsonl", [{"photo_id": "ph1", "image_url": "https://cdn/p", "width": 9}])
    rewrite_jsonl(tmp_path / "posts.jsonl", [{"post_id": "p", "media": [{"type": "photo", "id": "ph1", "url": "https://cdn/p"}]}])
    made = []

    def factory(routes):
        def make(**kw):
            made.append(mock_client(routes))
            return made[-1]
        return make
    monkeypatch.setattr(dl.httpx, "AsyncClient", factory({"https://cdn/p": [(200, b"img")]}))
    r1 = asyncio.run(dl.download_all(tmp_path, dl.collect_tasks(tmp_path)))
    assert [x.status for x in r1] == ["ok"]
    monkeypatch.setattr(dl.httpx, "AsyncClient", factory({"https://cdn/p": [(500, b"")]}))
    r2 = asyncio.run(dl.download_all(tmp_path, dl.collect_tasks(tmp_path)))
    assert [x.status for x in r2] == ["skipped"] and not made[-1].calls
    stats = dl.apply_local_paths(tmp_path)
    assert next(read_jsonl(tmp_path / "photos.jsonl"))["local_path"] == "media/photos/ph1.jpg"
    assert next(read_jsonl(tmp_path / "posts.jsonl"))["media"][0]["local_path"] == "media/photos/ph1.jpg"
    assert stats["photos"] == 1 and stats["posts_media"] == 1


def test_cap_videos_keeps_newest():
    tasks = [dl.Task(f"v{i}", "video", f"media/videos/v{i}.mp4", created_time=i) for i in range(5)]
    tasks.append(dl.Task("t", "thumbnail", "media/thumbnails/t.jpg", "u"))
    kept, dropped = dl.cap_videos(tasks, 2)
    assert sorted(t.media_id for t in kept if t.kind == "video") == ["v3", "v4"] and dropped == 3
    assert any(t.kind == "thumbnail" for t in kept)
    assert dl.cap_videos(tasks, None) == (tasks, 0)
