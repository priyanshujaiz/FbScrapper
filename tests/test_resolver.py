from pathlib import Path

import pytest

from fbscrapper.resolver import (
    InputKind, ProfileRef, ResolveError, UnsupportedUrl, json_blobs,
    owner_of_video, parse_url, profile_from_page, resolve,
)

FIX = Path(__file__).parent / "fixtures"
VIEWER = "100000000000000"

# The 8 links from the problem statement.
PS_TARGETS = [
    ("https://www.facebook.com/TinyTrouble3/reels/", None, "TinyTrouble3"),
    ("https://www.facebook.com/digitalsophiaaa/reels/", None, "digitalsophiaaa"),
    ("https://www.facebook.com/profile.php?id=61596767847159&sk=reels_tab", "61596767847159", None),
    ("https://www.facebook.com/Alexander.Blake5p/reels/", None, "Alexander.Blake5p"),
    ("https://www.facebook.com/profile.php?id=61596822062123&sk=reels_tab", "61596822062123", None),
    ("https://www.facebook.com/alexnazarovfilm/reels/", None, "alexnazarovfilm"),
    ("https://www.facebook.com/profile.php?id=100046911284829&sk=reels_tab", "100046911284829", None),
    ("https://www.facebook.com/profile.php?id=61595419017309&sk=reels_tab", "61595419017309", None),
]


@pytest.mark.parametrize("url,pid,vanity", PS_TARGETS)
def test_ps_targets_parse_as_profiles(url, pid, vanity):
    p = parse_url(url)
    assert (p.kind, p.profile_id, p.vanity) == (InputKind.PROFILE, pid, vanity)


@pytest.mark.parametrize("url,pid,vanity", [
    ("facebook.com/TinyTrouble3", None, "TinyTrouble3"),
    ("https://m.facebook.com/TinyTrouble3?ref=bookmarks", None, "TinyTrouble3"),
    ("https://web.facebook.com/TinyTrouble3/about", None, "TinyTrouble3"),
    ("https://www.facebook.com/people/Some-Name/100046911284829/", "100046911284829", None),
    ("https://www.facebook.com/100046911284829", "100046911284829", None),
    ("https://www.facebook.com/TinyTrouble3/posts/pfbid02abc", None, "TinyTrouble3"),
    ("https://www.facebook.com/friends/suggestions/?profile_id=61565136500619", "61565136500619", None),
    ("https://www.facebook.com/friends/requests/?profile_id=61565136500619", "61565136500619", None),
    ("https://www.facebook.com/story.php?story_fbid=pfbid0abc&id=100046911284829", "100046911284829", None),
    ("https://www.facebook.com/permalink.php?story_fbid=123&id=100046911284829", "100046911284829", None),
])
def test_profile_variants(url, pid, vanity):
    p = parse_url(url)
    assert (p.kind, p.profile_id, p.vanity) == (InputKind.PROFILE, pid, vanity)


@pytest.mark.parametrize("url,vid,vanity", [
    ("https://www.facebook.com/reel/1150730507692831", "1150730507692831", None),
    ("https://www.facebook.com/reel/1150730507692831/?s=fb_shorts_tab&mibextid=abc", "1150730507692831", None),
    ("https://m.facebook.com/reel/1150730507692831", "1150730507692831", None),
    ("https://www.facebook.com/watch/?v=1150730507692831", "1150730507692831", None),
    ("https://www.facebook.com/watch?v=1150730507692831&ref=sharing", "1150730507692831", None),
    ("https://www.facebook.com/video.php?v=1150730507692831", "1150730507692831", None),
    ("https://www.facebook.com/TinyTrouble3/videos/1150730507692831/", "1150730507692831", "TinyTrouble3"),
    ("https://www.facebook.com/TinyTrouble3/videos/funny-clip/1150730507692831", "1150730507692831", "TinyTrouble3"),
])
def test_video_variants(url, vid, vanity):
    p = parse_url(url)
    assert (p.kind, p.video_id, p.vanity) == (InputKind.VIDEO, vid, vanity)


@pytest.mark.parametrize("url", [
    "https://fb.watch/abcDEF123/",
    "https://www.facebook.com/share/r/1AbCdEfGh/",
    "https://www.facebook.com/share/v/1AbCdEfGh/",
])
def test_share_links(url):
    assert parse_url(url).kind is InputKind.SHARE


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=abc",
    "https://notfacebook.com/TinyTrouble3",
    "https://www.facebook.com/groups/12345",
    "https://www.facebook.com/watch/",
    "https://www.facebook.com/",
])
def test_unsupported(url):
    with pytest.raises(UnsupportedUrl):
        parse_url(url)


def test_tab_urls_vanity_and_id():
    v = ProfileRef("x", InputKind.PROFILE, vanity="TinyTrouble3")
    assert v.tab_url("reels") == "https://www.facebook.com/TinyTrouble3/reels_tab"
    assert v.tab_url("posts") == "https://www.facebook.com/TinyTrouble3"
    i = ProfileRef("x", InputKind.PROFILE, profile_id="61596767847159")
    assert i.tab_url("reels") == "https://www.facebook.com/profile.php?id=61596767847159&sk=reels_tab"
    assert i.tab_url("about") == "https://www.facebook.com/profile.php?id=61596767847159&sk=about"


def test_folder_names():
    assert ProfileRef("x", InputKind.PROFILE, "615", "TinyTrouble3").folder_name == "615_TinyTrouble3"
    assert ProfileRef("x", InputKind.PROFILE, "615").folder_name == "615"
    with pytest.raises(ResolveError):
        ProfileRef("x", InputKind.PROFILE, vanity="a").folder_name


def test_video_owner_ignores_preloaded_next_reel_and_viewer():
    blobs = json_blobs((FIX / "reel_page.html").read_text())
    own = owner_of_video(blobs, "1150730507692831", VIEWER)
    assert own["id"] == "61596937344919"
    assert own["vanity"] == "TinyTrouble3" and own["name"] == "Tiny Trouble"
    # and the decoy resolves to its own owner, proving we match by video id
    assert owner_of_video(blobs, "1798617861439748", VIEWER)["id"] == "61594449180726"


def test_video_owner_missing_raises():
    with pytest.raises(ResolveError):
        owner_of_video(json_blobs((FIX / "reel_page.html").read_text()), "999", VIEWER)


def test_profile_from_page_never_returns_viewer():
    blobs = json_blobs((FIX / "profile_page.html").read_text())
    info = profile_from_page(blobs, VIEWER)
    assert info["id"] == "61596937344919" != VIEWER
    assert info["vanity"] == "TinyTrouble3" and info["name"] == "Tiny Trouble"


def test_profile_from_page_expected_id_mismatch_raises():
    blobs = json_blobs((FIX / "profile_page.html").read_text())
    with pytest.raises(ResolveError):
        profile_from_page(blobs, VIEWER, expect_id="123")


def test_resolve_profile_needs_no_session():
    ref = resolve("https://www.facebook.com/TinyTrouble3/reels/")
    assert ref.vanity == "TinyTrouble3" and not ref.confirmed


def test_resolve_video_without_session_raises():
    with pytest.raises(ResolveError):
        resolve("https://www.facebook.com/reel/1150730507692831")
