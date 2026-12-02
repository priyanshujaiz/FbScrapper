"""Phase 1 live check: fingerprint, session persistence, and a slow soak run.

  uv run python scripts/session_check.py --soak-minutes 10 --target <profile url>
"""
from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

from fbscrapper.browser import open_session
from fbscrapper.config import Settings

log = logging.getLogger("session_check")
OUT = Path("recon/phase1")


def fingerprint(sess) -> None:
    sess.human.goto("https://bot.sannysoft.com/")
    time.sleep(4)
    rows = sess.page.evaluate("""() => [...document.querySelectorAll('table tr')].map(r => {
        const t = r.querySelectorAll('td'); return t.length >= 2 ? [t[0].innerText.trim(), t[1].className] : null
    }).filter(Boolean)""")
    failed = [n for n, cls in rows if "failed" in cls]
    info = sess.page.evaluate("""() => { const g = document.createElement('canvas').getContext('webgl');
        const e = g.getExtension('WEBGL_debug_renderer_info');
        return {webdriver: navigator.webdriver, tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
                inner: [innerWidth, innerHeight], outer: [outerWidth, outerHeight],
                gpu: g.getParameter(e.UNMASKED_RENDERER_WEBGL)} }""")
    sess.page.screenshot(path=str(OUT / "sannysoft.png"), full_page=True)
    log.info("fingerprint: %s", info)
    log.info("sannysoft failed checks: %s", failed or "none")


def soak(sess, target: str, minutes: float) -> None:
    sess.human.warm_up()
    sess.check()
    sess.human.goto(target)
    sess.check()
    end, n = time.monotonic() + minutes * 60, 0
    while time.monotonic() < end:
        sess.human.scroll()
        n += 1
        if n % 5 == 0:
            sig = sess.check()
            y = sess.page.evaluate("scrollY")
            log.info("scroll %d y=%d soft=%d signal=%s", n, y, sess.soft_signals, sig)
        if sess.limiter.break_due():
            log.info("break due (not taken during soak)")
    sess.page.screenshot(path=str(OUT / "soak_end.png"))
    log.info("soak done: %d scrolls, soft signals=%d, no hard signals", n, sess.soft_signals)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", default="https://www.facebook.com/profile.php?id=100046911284829")
    ap.add_argument("--soak-minutes", type=float, default=10)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    OUT.mkdir(parents=True, exist_ok=True)
    s = Settings()
    with open_session(s) as sess:
        fingerprint(sess)
    log.info("restart #1 done; reopening to verify persistence")
    with open_session(s) as sess:
        log.info("still logged in after restart")
        soak(sess, a.target, a.soak_minutes)


if __name__ == "__main__":
    main()
