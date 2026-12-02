"""Phase 0 smoke test: launch Chromium (headed via WSLg) and screenshot a page."""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

out = Path(sys.argv[1] if len(sys.argv) > 1 else "smoke.png")
with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    page = browser.new_page()
    page.goto("https://www.facebook.com/", wait_until="domcontentloaded")
    print("title:", page.title())
    print("webdriver flag:", page.evaluate("navigator.webdriver"))
    page.screenshot(path=str(out))
    browser.close()
print("saved", out)
