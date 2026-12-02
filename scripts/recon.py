"""Phase 0 recon tool.

Modes:
  login    Open a persistent browser profile so a human can log in once.
           The session (cookies/localStorage) is saved to sessions/<name>/.
  capture  Open a URL, scroll gently, and dump every GraphQL response + the
           page HTML into recon/<label>/ for offline study.

Examples:
  uv run python scripts/recon.py login
  uv run python scripts/recon.py capture https://www.facebook.com/TinyTrouble3/reels/ --label tiny_reels
  uv run python scripts/recon.py capture <url> --logged-out --label tiny_reels_anon
"""
from __future__ import annotations

import argparse
import json
import random
import re
import time
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs

from playwright.sync_api import BrowserContext, Response, sync_playwright

from fbscrapper.browser import open_session
from fbscrapper.config import Settings

ROOT = Path(__file__).resolve().parent.parent
RECON = ROOT / "recon"

LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled"]
VIEWPORT = {"width": 1366, "height": 768}


def open_context(p, session: None) -> BrowserContext:
    """Throwaway logged-out context (no stored identity)."""
    browser = p.chromium.launch(headless=False, args=LAUNCH_ARGS)
    return browser.new_context(viewport=VIEWPORT, locale="en-US")


def cmd_login(args) -> None:
    # Same identity/fingerprint as the crawler; login check disabled for this one.
    with open_session(Settings(session=args.session), require_login=False) as sess:
        sess.page.goto("https://www.facebook.com/")
        input("Log in in the browser window (handle 2FA), then press Enter here... ")
        logged_in = any(c["name"] == "c_user" for c in sess.ctx.cookies())
        print("Logged in:", logged_in)


def friendly_name(resp: Response) -> tuple[str, str]:
    body = resp.request.post_data or ""
    q = parse_qs(body)
    return (q.get("fb_api_req_friendly_name", ["unknown"])[0], q.get("doc_id", [""])[0])


def _capture(page, args, out, on_response, check, scroll=None) -> None:
    if on_response:
        page.on("response", on_response)
        page.goto(args.url, wait_until="domcontentloaded")
        time.sleep(random.uniform(4, 7))
    (out / "initial.html").write_text(page.content(), encoding="utf-8")
    page.screenshot(path=str(out / "initial.png"))
    last_height, stale = 0, 0
    for i in range(args.scrolls):
        if scroll:
            scroll()
        else:
            page.mouse.wheel(0, random.randint(500, 1100))
            time.sleep(random.uniform(2.0, 4.5))
        if i % 5 == 4:
            check()
        h = page.evaluate("document.body.scrollHeight")
        stale = stale + 1 if h == last_height else 0
        last_height = h
        print(f"scroll {i + 1}/{args.scrolls} height={h}")
        if stale >= 5:
            print("height stable for 5 scrolls; stopping")
            break
    (out / "final.html").write_text(page.content(), encoding="utf-8")
    page.screenshot(path=str(out / "final.png"))


def cmd_capture(args) -> None:
    out = RECON / args.label
    gql_dir = out / "graphql"
    gql_dir.mkdir(parents=True, exist_ok=True)
    names: Counter[str] = Counter()
    index: list[dict] = []
    seq = 0

    def on_response(resp: Response) -> None:
        nonlocal seq
        if "/api/graphql" not in resp.url:
            return
        try:
            text = resp.text()
        except Exception:
            return
        name, doc_id = friendly_name(resp)
        seq += 1
        names[name] += 1
        safe = re.sub(r"[^A-Za-z0-9_]", "_", name)
        fname = f"{seq:04d}_{safe}.txt"
        (gql_dir / fname).write_text(text, encoding="utf-8")
        index.append({"seq": seq, "friendly_name": name, "doc_id": doc_id,
                      "status": resp.status, "bytes": len(text), "file": fname})

    if args.logged_out:
        with sync_playwright() as p:
            ctx = open_context(p, None)
            page = ctx.new_page()
            _capture(page, args, out, on_response, lambda: None)
            ctx.close()
    else:
        with open_session(Settings(session=args.session)) as sess:
            sess.page.on("response", on_response)
            sess.human.goto(args.url)
            sess.check()
            _capture(sess.page, args, out, None, sess.check, sess.human.scroll)

    (out / "index.json").write_text(json.dumps(index, indent=2))
    print(f"\nSaved {seq} GraphQL responses to {out}")
    for n, c in names.most_common():
        print(f"  {c:4d}  {n}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default="burner", help="session profile name under sessions/")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login")
    c = sub.add_parser("capture")
    c.add_argument("url")
    c.add_argument("--label", required=True)
    c.add_argument("--scrolls", type=int, default=15)
    c.add_argument("--logged-out", action="store_true")
    args = ap.parse_args()
    {"login": cmd_login, "capture": cmd_capture}[args.cmd](args)


if __name__ == "__main__":
    main()
