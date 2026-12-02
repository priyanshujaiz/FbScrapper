import gzip
from pathlib import Path

import pytest

from fbscrapper import detect
from fbscrapper.detect import Severity, check_graphql, check_text, check_url

FIX = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("url", [
    "https://www.facebook.com/checkpoint/1501092823525282/?next=x",
    "https://www.facebook.com/login/?next=https%3A%2F%2Fwww.facebook.com%2F",
    "https://www.facebook.com/login.php",
    "https://www.facebook.com/two_step_verification/authentication/",
    "https://www.facebook.com/recover/initiate/",
])
def test_bad_urls_are_hard(url):
    sig = check_url(url)
    assert sig and sig.severity is Severity.HARD


@pytest.mark.parametrize("url", [
    "https://www.facebook.com/TinyTrouble3",
    "https://www.facebook.com/TinyTrouble3/reels_tab",
    "https://www.facebook.com/profile.php?id=100046911284829&sk=reels_tab",
    "https://www.facebook.com/reel/1150730507692831/",
    "https://www.facebook.com/loginapproval_fan_page",   # vanity that merely starts with "login"
])
def test_normal_urls_pass(url):
    assert check_url(url) is None


@pytest.mark.parametrize("text", [
    "You’re Temporarily Blocked\nIt looks like you were misusing this feature by going too fast.",
    "We suspect automated behaviour on your account",
    "Help us confirm it's you",
    "Your account has been locked",
    "Security check\nEnter the characters you see",
])
def test_block_texts_are_hard(text):
    sig = check_text(text)
    assert sig and sig.severity is Severity.HARD


def test_normal_text_passes():
    assert check_text("Tiny Trouble\n87K followers • 0 following\nDigital creator") is None


def test_graphql_error_codes():
    assert check_graphql('{"error":1357001,"errorSummary":"Not logged in"}').severity is Severity.HARD
    assert check_graphql('{"errors":[{"code":1390008}]}').severity is Severity.HARD
    assert check_graphql('{"errors":[{"message":"Rate limit exceeded"}]}').severity is Severity.SOFT


@pytest.mark.parametrize("name", [p.name for p in FIX.glob("*.gz")])
def test_real_responses_not_flagged(name):
    body = gzip.decompress((FIX / name).read_bytes()).decode()
    assert check_graphql(body) is None


def test_raise_if_hard():
    with pytest.raises(detect.BlockedError):
        detect.raise_if_hard(check_url("https://www.facebook.com/checkpoint/1/"))
