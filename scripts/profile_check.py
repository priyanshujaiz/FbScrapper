"""Phase 3 live check: crawl profile + About for the given URLs -> output/<folder>/profile.json

  uv run python scripts/profile_check.py <profile url> [<profile url> ...]
"""
import logging
import sys
from pathlib import Path

from fbscrapper.browser import open_session
from fbscrapper.profile import crawl_profile
from fbscrapper.resolver import resolve

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("profile_check")

with open_session() as sess:
    sess.human.warm_up()
    for url in sys.argv[1:]:
        ref = resolve(url, sess)
        prof = crawl_profile(ref, sess, Path("output") / "_tmp")
        out = Path("output") / ref.folder_name
        out.mkdir(parents=True, exist_ok=True)
        tmp = Path("output") / "_tmp" / "media"
        if tmp.exists():
            (out / "media").mkdir(exist_ok=True)
            for f in tmp.rglob("*.*"):
                dest = out / f.relative_to(tmp.parent)
                dest.parent.mkdir(parents=True, exist_ok=True)
                f.replace(dest)
        (out / "profile.json.tmp").write_text(prof.model_dump_json(indent=2))
        (out / "profile.json.tmp").replace(out / "profile.json")
        log.info("%s: about=%d sections=%s warnings=%s", ref.folder_name, len(prof.about),
                 prof.about_sections_seen, prof.warnings)
