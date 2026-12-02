"""Phase 2 live check: resolve every target (and optional extra video links) to a
confirmed ProfileRef and write output/targets.json.

  uv run python scripts/resolve_targets.py targets.txt [--extra <video url> ...]
"""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from fbscrapper.browser import open_session
from fbscrapper.detect import BlockedError
from fbscrapper.resolver import InputKind, ResolveError, confirm_profile, resolve

log = logging.getLogger("resolve_targets")
UNAVAILABLE = ("this content isn't available", "this page isn't available",
               "content isn't available right now")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--extra", nargs="*", default=[])
    ap.add_argument("--out", default="output/targets.json")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    urls = [l.strip() for l in Path(a.file).read_text().splitlines() if l.strip()] + a.extra
    results = []
    with open_session() as sess:
        sess.human.warm_up()
        for url in urls:
            entry = {"input_url": url}
            try:
                ref = resolve(url, sess)
                if ref.input_kind is InputKind.PROFILE:
                    confirm_profile(ref, sess)
                entry.update(ref.to_dict(), folder=ref.folder_name, status="ok")
            except BlockedError:
                raise
            except ResolveError as e:
                text = sess.page.evaluate("document.body.innerText.slice(0, 2000)").lower()
                entry.update(status="unavailable" if any(u in text for u in UNAVAILABLE) else "error",
                             error=str(e), page_url=sess.page.url)
            log.info("%s -> %s", url, {k: entry.get(k) for k in ("status", "profile_id", "vanity", "name")})
            results.append(entry)
            for _ in range(2):          # look at the page a little, like a person would
                sess.human.scroll()
    Path(a.out).write_text(json.dumps(results, indent=2, ensure_ascii=False))
    ok = sum(r["status"] == "ok" for r in results)
    log.info("resolved %d/%d -> %s", ok, len(results), a.out)


if __name__ == "__main__":
    main()
