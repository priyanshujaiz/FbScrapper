"""Phase 0: lock in the response shapes observed during recon."""
import gzip
import re
from pathlib import Path

import pytest

from fbscrapper.gql import parse_graphql_body

FIX = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return gzip.decompress((FIX / name).read_bytes()).decode("utf-8")


def test_body_is_multi_object_stream():
    objs = parse_graphql_body(load("reels_tab_page.txt.gz"))
    assert len(objs) > 1
    assert "data" in objs[0]
    assert all("path" in o for o in objs[1:] if "label" in o)


def test_reels_page_structure():
    root = parse_graphql_body(load("reels_tab_page.txt.gz"))[0]["data"]["node"]
    shorts = root["aggregated_fb_shorts"]
    assert shorts["edges"], "expected reel edges"
    assert set(shorts["page_info"]) >= {"end_cursor", "has_next_page"}
    node = shorts["edges"][0]["profile_reel_node"]["node"]
    assert node["post_id"] and node["creation_time"]
    assert node["attachments"][0]["media"]["permalink_url"].startswith("https://www.facebook.com/reel/")


@pytest.mark.parametrize("name,has_next", [
    ("timeline_page_mid.txt.gz", "true"),
    ("timeline_page_last.txt.gz", "false"),
])
def test_timeline_pagination_flag(name, has_next):
    raw = load(name)
    parse_graphql_body(raw)  # must be valid JSON stream
    assert f'"has_next_page":{has_next}' in raw


def test_timeline_has_engagement_counts():
    raw = load("timeline_page_mid.txt.gz")
    assert re.search(r'"reaction_count":\{"count":\d+', raw)
    assert re.search(r'"share_count":\{"count":\d+', raw)


def test_no_viewer_id_leak():
    for f in FIX.glob("*.gz"):
        assert "c_user" not in load(f.name)
