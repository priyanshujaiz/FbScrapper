"""Remove the viewer (burner account) from test fixtures: id, full name, first name,
and avatar URLs on the viewer's own objects. Prints counts only, never the values.

  uv run python scripts/scrub_fixtures.py            # scrub in place
  uv run python scripts/scrub_fixtures.py --check    # exit 1 if anything leaks
"""
from __future__ import annotations

import gzip
import json
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures"
PLACEHOLDER_ID = "100000000000000"
PLACEHOLDER_NAME = "Viewer Account"


def viewer_identity() -> tuple[str, str]:
    """Offline only: never opens Facebook. Reads the cached identity from
    sessions/burner/viewer.json, or derives it once from saved recon HTML."""
    cache = ROOT / "sessions" / "burner" / "viewer.json"
    if cache.exists():
        d = json.loads(cache.read_text())
        return d["id"], d["name"]
    with sync_playwright() as p:   # reads the cookie store only; no page is opened
        c = p.chromium.launch_persistent_context(str(ROOT / "sessions" / "burner"), headless=True)
        try:
            vid = next(k["value"] for k in c.cookies("https://www.facebook.com") if k["name"] == "c_user")
        finally:
            c.close()
    for html_file in (ROOT / "recon").rglob("*.html"):
        html = html_file.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r'"id":"%s"[^{}]{0,200}?"name":"([^"]+)"' % vid, html)
        if m:
            name = json.loads(f'"{m.group(1)}"')
            cache.write_text(json.dumps({"id": vid, "name": name}))
            return vid, name
    sys.exit("viewer name not found in recon/*.html; capture any logged-in page first")


def _scrub_obj(o, vid_set):
    if isinstance(o, dict):
        if o.get("id") in vid_set:
            for k, v in list(o.items()):
                if isinstance(v, dict) and "uri" in v:
                    o[k] = {**v, "uri": "https://example.invalid/viewer.jpg"}
        for v in o.values():
            _scrub_obj(v, vid_set)
    elif isinstance(o, list):
        for v in o:
            _scrub_obj(v, vid_set)


def scrub_text(t: str, vid: str, name: str) -> str:
    t = t.replace(vid, PLACEHOLDER_ID).replace(name, PLACEHOLDER_NAME)
    first = name.split()[0]
    t = re.sub(rf"(?<![A-Za-z]){re.escape(first)}(?![A-Za-z])", "Viewer", t)
    return t


def scrub_file(path: Path, vid: str, name: str) -> None:
    gz = path.suffix == ".gz"
    raw = gzip.open(path, "rt").read() if gz else path.read_text()
    t = scrub_text(raw, vid, name)
    if path.name.endswith(".txt.gz"):   # newline-delimited GraphQL objects
        lines = []
        for line in t.splitlines():
            if line.strip():
                o = json.loads(line)
                _scrub_obj(o, {PLACEHOLDER_ID})
                lines.append(json.dumps(o, ensure_ascii=False, separators=(",", ":")))
        t = "\n".join(lines)
    (gzip.open(path, "wt") if gz else open(path, "w")).write(t)


def leaks(path: Path, vid: str, name: str) -> int:
    t = gzip.open(path, "rt").read() if path.suffix == ".gz" else path.read_text()
    first = name.split()[0]
    return t.count(vid) + t.count(name) + len(re.findall(rf"(?<![A-Za-z]){re.escape(first)}(?![A-Za-z])", t))


def main() -> None:
    vid, name = viewer_identity()
    check = "--check" in sys.argv
    bad = 0
    for f in sorted(p for p in FIX.iterdir() if p.is_file()):
        if not check:
            scrub_file(f, vid, name)
        n = leaks(f, vid, name)
        bad += n
        print(f"{f.name:32} leaks={n}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
