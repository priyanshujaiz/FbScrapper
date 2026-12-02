from fbscrapper.feeds import join_tabs
from fbscrapper.storage import JsonlWriter, read_jsonl, rewrite_jsonl


def test_dedup_and_reopen(tmp_path):
    p = tmp_path / "posts.jsonl"
    w = JsonlWriter(p, "post_id")
    assert w.write({"post_id": "1"}) and not w.write({"post_id": "1"}) and w.write({"post_id": "2"})
    w.close()
    w2 = JsonlWriter(p, "post_id")
    assert w2.count == 2 and not w2.write({"post_id": "2"})
    w2.close()


def test_truncated_tail_is_repaired(tmp_path):
    p = tmp_path / "posts.jsonl"
    p.write_text('{"post_id": "1"}\n{"post_id": "2"}\n{"post_id": "3", "te')   # crash mid-write
    w = JsonlWriter(p, "post_id")
    assert w.count == 2
    w.write({"post_id": "3"})
    w.close()
    assert [r["post_id"] for r in read_jsonl(p)] == ["1", "2", "3"]


def test_join_tabs(tmp_path):
    rewrite_jsonl(tmp_path / "posts.jsonl", [{"post_id": "p1", "comment_count": 5, "share_count": 2,
        "reactions": {"total": 9}, "media": [{"type": "video", "id": "v1"}]}])
    rewrite_jsonl(tmp_path / "reels.jsonl", [{"video_id": "v1"}, {"video_id": "v2"}])
    rewrite_jsonl(tmp_path / "videos.jsonl", [{"video_id": "v1", "view_count": 1234}])
    stats = join_tabs(tmp_path)
    reels = {r["video_id"]: r for r in read_jsonl(tmp_path / "reels.jsonl")}
    assert reels["v1"]["comment_count"] == 5 and reels["v1"]["view_count"] == 1234
    assert reels["v1"]["reaction_count"] == 9 and reels["v1"]["post_id"] == "p1"
    assert next(read_jsonl(tmp_path / "posts.jsonl"))["view_count"] == 1234
    assert stats["reels_without_post"] == 1
