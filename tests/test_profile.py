import gzip
import json
from pathlib import Path

import pytest

from fbscrapper.models import Profile
from fbscrapper.profile import (
    parse_about_bodies, parse_count, parse_header, parse_public_meta, photo_full_res,
)
from fbscrapper.resolver import json_blobs

FIX = Path(__file__).parent / "fixtures"


def gz(name):
    return gzip.open(FIX / name, "rt").read()


@pytest.mark.parametrize("text,expected", [
    ("87K followers", 87_000), ("8M followers", 8_000_000), ("1.2K", 1_200),
    ("2.5M", 2_500_000), ("8,057,298 followers", 8_057_298), ("353,681", 353_681),
    ("0 following", 0), ("3 following", 3), ("1.234", 1_234), ("12 345", 12_345),
    ("8,1 M", 8_100_000), ("1B", 1_000_000_000), ("", None), (None, None), ("no digits", None),
])
def test_parse_count(text, expected):
    assert parse_count(text) == expected


def test_header_tiny_trouble():
    h = parse_header(json_blobs(gz("header_tiny_main.html.gz")), "61596937344919")
    assert h["profile_photo"].photo_id == "122094588627564578"
    assert (h["profile_photo"].width, h["profile_photo"].height) == (1254, 1254)
    assert h["cover_photo"].photo_id == "122094588615564578"
    assert h["is_verified"] is False
    assert h["category"] == "Digital creator"
    assert h["bio"].startswith("\U0001f476")
    assert h["followers"].value == 87_000 and h["followers"].exact is False
    assert h["following"].value == 0


def test_header_verified_profile():
    h = parse_header(json_blobs(gz("header_p7_main.html.gz")), "100046911284829")
    assert h["is_verified"] is True
    assert h["category"] == "Musician/band"
    assert h["followers"].value == 8_000_000
    assert h["profile_photo"].width == 2048


def test_public_meta_exact_counts_and_location():
    html = ('<meta name="description" content="Johnny Valentine, Los Angeles. 8,057,298 followers '
            '&#xb7; 688,433 talking about this. I create music&#x2026;" />')
    m = parse_public_meta(html, "Johnny Valentine")
    assert m["followers"].value == 8_057_298 and m["followers"].exact
    assert m["talking_about"].value == 688_433
    assert m["location"] == "Los Angeles"


def test_public_meta_without_location():
    html = '<meta name="description" content="Tiny Trouble. 88,194 followers &#xb7; 353,681 talking about this. bio" />'
    m = parse_public_meta(html, "Tiny Trouble")
    assert m["followers"].value == 88_194 and "location" not in m


def test_public_meta_missing():
    assert parse_public_meta("<html></html>") == {}


def test_about_fields_generic_and_deduplicated():
    data = json.loads(gz("about_sections.json.gz"))
    fields = parse_about_bodies([tuple(x) for x in data])
    by = {f.field_type: f for f in fields}
    assert by["category"].value == "Digital creator"
    assert by["languages"].label == "Languages"
    assert by["profile_email"].section == "directory_contact_info"
    assert by["bio"].section == "directory_intro"
    assert len(fields) == len({(f.field_type, f.value) for f in fields})


def test_photo_full_resolution():
    full = photo_full_res(json_blobs(gz("photo_viewer.html.gz")), "122094588615564578")
    assert (full["width"], full["height"]) == (2060, 763)
    assert full["url"].startswith("https://scontent")


def test_profile_model_roundtrip():
    p = Profile(profile_id="1", url="https://www.facebook.com/x")
    assert Profile.model_validate_json(p.model_dump_json()) == p


def test_header_friends_count():
    blobs = [{"profile_social_context": {"content": [{"text": {"text": "1.2K friends"}},
                                                     {"text": {"text": "340 followers"}}]}}]
    h = parse_header(blobs, "1")
    assert h["friends"].value == 1200 and h["friends"].exact is False
    assert h["followers"].value == 340 and h["followers"].exact is True
