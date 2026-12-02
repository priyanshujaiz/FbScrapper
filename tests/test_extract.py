import gzip
import json
from pathlib import Path

from fbscrapper.extract import dash_map, extract_connection, parse_items
from fbscrapper.gql import parse_graphql_body

FIX = Path(__file__).parent / "fixtures"


def objs(name):
    return parse_graphql_body(gzip.open(FIX / name, "rt").read())


def test_timeline_stream_edges_and_page_info():
    page = extract_connection(objs("timeline_page_mid.txt.gz"), "timeline_list_feed_units")
    assert len(page.nodes) == 3          # edge 0 in main object + 2 @stream edges
    assert page.has_next_page is True and page.end_cursor


def test_last_page_ends_feed():
    page = extract_connection(objs("timeline_page_last.txt.gz"), "timeline_list_feed_units")
    assert page.has_next_page is False


def test_post_fields_complete():
    posts, _ = parse_items("posts", objs("timeline_page_mid.txt.gz"))
    assert len(posts) == 3
    for p in posts:
        assert p.post_id and p.created_time and p.created_at and p.url and p.text
        assert p.author_id == "100046911284829"
        assert p.reactions.total and p.reactions.by_type
        assert sum(p.reactions.by_type.values()) <= p.reactions.total
        assert p.comment_count is not None and p.share_count is not None
        assert p.media
    first = next(p for p in posts if p.post_id == "1699990824907944")
    assert (first.reactions.total, first.comment_count, first.share_count) == (16887, 538, 810)
    assert first.reactions.by_type["like"] == 14002
    v = first.media[0]
    assert v.type == "video" and v.duration_s == 177.167 and (v.width, v.height) == (3840, 2160)
    assert v.streams and v.streams.video_url and v.streams.audio_url
    assert (v.streams.video_width, v.streams.video_height) == (1920, 1080)   # capped at 1080p
    assert (v.streams.best_width, v.streams.best_height) == (2560, 1440)     # best still recorded


def test_top_comments_exclude_viewer_placeholder():
    posts, _ = parse_items("posts", objs("timeline_page_mid.txt.gz"))
    cs = [c for p in posts for c in p.top_comments]
    assert cs and all(c.text for c in cs)
    assert all(c.author_id != "100000000000000" for c in cs)


def test_dash_map_capped_stream():
    dm = dash_map(objs("timeline_page_mid.txt.gz"))
    s = dm["1642146833860165"]
    assert s.video_height == 1080 and s.best_height == 1440 and s.audio_url and s.video_codec
    assert dash_map(objs("timeline_page_mid.txt.gz"), max_short_side=720)["1642146833860165"].video_height == 720


def test_choose_representation_portrait_and_fallback():
    from fbscrapper.extract import choose_representation
    reps = [{"mime_type": "video/mp4", "base_url": "a", "width": 720, "height": 1280, "bandwidth": 1},
            {"mime_type": "video/mp4", "base_url": "b", "width": 1080, "height": 1920, "bandwidth": 2},
            {"mime_type": "video/mp4", "base_url": "c", "width": 1440, "height": 2560, "bandwidth": 3},
            {"mime_type": "audio/mp4", "base_url": "x"}]
    assert choose_representation(reps)["base_url"] == "b"          # portrait 1080x1920 counts as 1080p
    assert choose_representation(reps[2:], 1080)["base_url"] == "c"   # all above cap -> smallest
    assert choose_representation([{"mime_type": "audio/mp4", "base_url": "x"}]) is None


def test_reels_page():
    reels, page = parse_items("reels", objs("reels_tab_page.txt.gz"))
    assert len(reels) == 5 and page.has_next_page is False
    for r in reels:
        assert r.video_id and r.url.startswith("https://www.facebook.com/reel/")
        assert r.created_time and r.duration_s and r.streams and r.streams.audio_url


def test_videos_tab_page():
    vids, page = parse_items("videos", objs("videos_tab_page.txt.gz"))
    assert len(vids) == 6 and page.has_next_page is True
    v = vids[0]
    assert v.view_count and v.reaction_count and v.title and v.created_time and v.duration_s


def test_photos_tab_page():
    photos, page = parse_items("photos", objs("photos_tab_page.txt.gz"))
    assert len(photos) == 8 and page.has_next_page is True
    assert all(p.photo_id and p.image_url and p.width for p in photos)


def test_items_are_json_serialisable():
    for tab, f in [("posts", "timeline_page_mid.txt.gz"), ("reels", "reels_tab_page.txt.gz"),
                   ("videos", "videos_tab_page.txt.gz"), ("photos", "photos_tab_page.txt.gz")]:
        items, _ = parse_items(tab, objs(f))
        json.dumps([i.model_dump(mode="json") for i in items])
