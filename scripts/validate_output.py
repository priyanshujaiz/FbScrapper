"""Validate crawled output folders.

Per profile: every JSONL line passes its schema, no duplicate ids, every
local_path exists on disk, manifest checksums match (with --hash), tab
statuses from state.json, and coverage numbers.

  uv run python scripts/validate_output.py output/*/       # all profiles
  uv run python scripts/validate_output.py output/<folder> --hash

Exit code 1 if any hard problem is found.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from fbscrapper.models import PhotoItem, Post, Profile, Reel, VideoItem
from fbscrapper.storage import read_jsonl

TABS = {"posts": (Post, "post_id"), "reels": (Reel, "video_id"),
        "videos": (VideoItem, "video_id"), "photos": (PhotoItem, "photo_id")}


def validate(d: Path, check_hash: bool) -> tuple[dict, list[str], list[str]]:
    problems, notes, row = [], [], {"folder": d.name}
    if (d / "profile.json").exists():
        try:
            prof = Profile.model_validate_json((d / "profile.json").read_text())
            row["name"] = prof.name
            row["followers"] = prof.followers.value if prof.followers else None
            for key in ("profile_photo", "cover_photo"):
                img = getattr(prof, key)
                if img and img.local_path and not (d / img.local_path).exists():
                    problems.append(f"{key} file missing: {img.local_path}")
        except ValidationError as e:
            problems.append(f"profile.json invalid: {e.error_count()} errors")
    else:
        problems.append("profile.json missing")

    state = json.loads((d / "state.json").read_text())["tabs"] if (d / "state.json").exists() else {}
    for tab, (model, key) in TABS.items():
        rows = list(read_jsonl(d / f"{tab}.jsonl"))
        st = state.get(tab, {})
        row[tab] = f"{len(rows)} ({st.get('status', '-')})"
        if st.get("status") not in ("complete", "empty"):
            (problems if st.get("status") in (None, "running") else notes).append(
                f"{tab}: status={st.get('status')} {st.get('reason') or ''}".strip())
        ids = Counter(str(r.get(key)) for r in rows)
        dups = [k for k, c in ids.items() if c > 1]
        if dups:
            problems.append(f"{tab}: {len(dups)} duplicate ids")
        bad = 0
        for r in rows:
            try:
                model.model_validate(r)
            except ValidationError:
                bad += 1
        if bad:
            problems.append(f"{tab}: {bad} rows fail schema")
        paths = []
        for r in rows:
            paths += [m.get("local_path") for m in r.get("media", [])] if tab == "posts" else [r.get("local_path")]
        missing = [p for p in paths if p and not (d / p).exists()]
        unlinked = sum(1 for p in paths if not p)
        if missing:
            problems.append(f"{tab}: {len(missing)} local_path entries point to missing files")
        if unlinked:
            notes.append(f"{tab}: {unlinked} media items without a local file")
        if tab == "posts" and rows:
            row["posts_no_reactions"] = sum(1 for r in rows if (r.get("reactions") or {}).get("total") is None)

    man = {r["dest"]: r for r in read_jsonl(d / "media" / "manifest.jsonl")}
    st_counts = Counter(r["status"] for r in man.values())
    row["media"] = dict(st_counts)
    if check_hash:
        mism = [k for k, r in man.items() if r["status"] == "ok" and (d / k).exists()
                and hashlib.sha256((d / k).read_bytes()).hexdigest() != r.get("sha256")]
        if mism:
            problems.append(f"{len(mism)} files fail sha256")
    row["size_mb"] = round(sum(p.stat().st_size for p in d.rglob("*") if p.is_file()) / 1e6, 1)
    return row, problems, notes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folders", nargs="+")
    ap.add_argument("--hash", action="store_true", help="re-verify sha256 of every media file")
    ap.add_argument("--json", help="write the report to this file")
    a = ap.parse_args()
    report, failed = [], False
    for f in a.folders:
        d = Path(f)
        if not (d / "state.json").exists():
            continue
        row, problems, notes = validate(d, a.hash)
        row["problems"], row["notes"] = problems, notes
        report.append(row)
        failed |= bool(problems)
        flag = "FAIL" if problems else "ok  "
        print(f"{flag} {d.name:36} posts={row['posts']:16} reels={row['reels']:14} videos={row['videos']:14} "
              f"photos={row['photos']:14} media={row['media']} {row['size_mb']}MB")
        for p in problems:
            print(f"       ! {p}")
        for n in notes:
            print(f"       - {n}")
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
