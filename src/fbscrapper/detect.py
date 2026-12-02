"""Detect checkpoints, blocks, logouts and rate-limit errors.

HARD signals stop the whole run (state is saved, a screenshot is taken, no retry).
SOFT signals tell the caller to back off and slow down.

To avoid false positives from user content (a post saying "security check"),
body text is only inspected on short interstitial pages; on normal pages we only
look at the URL, title and dialog text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from playwright.sync_api import BrowserContext, Page


class Severity(str, Enum):
    HARD = "hard"
    SOFT = "soft"


@dataclass(frozen=True)
class Signal:
    severity: Severity
    reason: str
    evidence: str = ""


class BlockedError(RuntimeError):
    def __init__(self, signal: Signal):
        super().__init__(f"{signal.reason}: {signal.evidence[:120]}")
        self.signal = signal


_URL_RULES: list[tuple[str, str]] = [
    (r"/checkpoint/", "checkpoint"),
    (r"two_step_verification|/two_factor/", "two-factor challenge"),
    (r"/login(/|\.php|\?|$)", "logged out (login page)"),
    (r"/recover/", "account recovery"),
    (r"/disabled/|/suspended/", "account disabled"),
]

_TEXT_RULES: list[tuple[str, str]] = [
    (r"you'?re temporarily (blocked|restricted)", "temporarily blocked"),
    (r"misusing this feature by going too fast", "going too fast warning"),
    (r"we suspect automated behaviou?r", "automation suspected"),
    (r"your account has been (locked|disabled|suspended)", "account locked"),
    (r"we suspended your account", "account suspended"),
    (r"(help us )?confirm (it'?s you|you'?re human|your identity)", "identity confirmation"),
    (r"enter the characters you see|security check", "captcha / security check"),
    (r"log in to continue|you must log in", "logged out"),
]

# GraphQL / ajax error codes seen in FB responses.
_GQL_HARD = {
    "1357001": "not logged in",
    "1390008": "feature blocked (going too fast)",
    "368": "temporarily blocked",
    "1357004": "session expired",
}
_GQL_SOFT_PATTERNS = [r"rate limit", r"please try again later", r'"code":\s*1675004']

INTERSTITIAL_MAX_CHARS = 3000


def _norm(text: str) -> str:
    return text.replace("’", "'").lower()


def check_url(url: str) -> Signal | None:
    for pat, reason in _URL_RULES:
        if re.search(pat, url):
            return Signal(Severity.HARD, reason, url)
    return None


def check_text(text: str) -> Signal | None:
    t = _norm(text)
    for pat, reason in _TEXT_RULES:
        m = re.search(pat, t)
        if m:
            return Signal(Severity.HARD, reason, t[max(0, m.start() - 40): m.end() + 40])
    return None


def check_graphql(body: str) -> Signal | None:
    """Inspect a GraphQL response body for error codes (cheap string scan)."""
    if '"error' not in body and "rate limit" not in body.lower():
        return None
    for code, reason in _GQL_HARD.items():
        if re.search(rf'"(error|code)":\s*{code}\b', body):
            return Signal(Severity.HARD, reason, f"code {code}")
    for pat in _GQL_SOFT_PATTERNS:
        if re.search(pat, body, re.I):
            return Signal(Severity.SOFT, "rate limited", pat)
    return None


def check_cookies(ctx: BrowserContext) -> Signal | None:
    names = {c["name"] for c in ctx.cookies("https://www.facebook.com")}
    if "c_user" not in names:
        return Signal(Severity.HARD, "logged out (c_user cookie missing)")
    return None


def check_page(page: Page) -> Signal | None:
    """Full check of the current page. Returns the first signal found."""
    sig = check_url(page.url)
    if sig:
        return sig
    snap = page.evaluate("""() => ({
        title: document.title,
        dialogs: [...document.querySelectorAll('[role=dialog],[role=alertdialog]')]
                   .map(d => d.innerText).join('\\n').slice(0, 5000),
        body: (document.body && document.body.innerText || '').slice(0, %d),
        bodyLen: (document.body && document.body.innerText || '').length,
    })""" % (INTERSTITIAL_MAX_CHARS + 1))
    sig = check_text(snap["title"]) or check_text(snap["dialogs"])
    if sig:
        return sig
    if snap["bodyLen"] <= INTERSTITIAL_MAX_CHARS:
        sig = check_text(snap["body"])
        if sig:
            return sig
    return check_cookies(page.context)


def raise_if_hard(sig: Signal | None) -> Signal | None:
    if sig and sig.severity is Severity.HARD:
        raise BlockedError(sig)
    return sig
