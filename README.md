# FbScrapper

A crawler that takes a Facebook profile or video URL and downloads everything
publicly visible on the profile behind it: profile details, About, every post,
reel, video and photo, with engagement counts, as JSON plus the media files.

It drives a real browser the way a person would, reads the data Facebook's own
page loads (GraphQL responses), checkpoints after every page so long feeds can
be resumed, and downloads media straight from the CDN without using the account.

- [Quick start](#quick-start)
- [Output](#output)
- [How it works](#how-it-works)
- [Key design decisions](#key-design-decisions)
- [Staying undetected](#staying-undetected)
- [Complete coverage: stalls and resume](#complete-coverage-stalls-and-resume)
- [Scaling to thousands of profiles](#scaling-to-thousands-of-profiles)
- [Testing](#testing)
- [Results for the 8 target profiles](#results-for-the-8-target-profiles)
- [Known limitations](#known-limitations)

---

## Quick start

**Requirements:** Python 3.12+, [uv](https://docs.astral.sh/uv/), ffmpeg, and a
Facebook account dedicated to crawling (not your personal one).
Developed on Ubuntu 24.04 under WSL2 (Windows 11, WSLg for the visible browser);
any Linux or macOS desktop works.

```bash
git clone git@github.com:priyanshujaiz/FbScrapper.git && cd FbScrapper
uv sync                                  # Python dependencies
uv run playwright install chromium       # browser
sudo apt install ffmpeg                  # video/audio merging

# One-time: log in by hand. The session is saved in sessions/burner/ and reused.
uv run python scripts/recon.py login
```

Crawl one profile, or a video whose owner should be crawled:

```bash
uv run python -m fbscrapper crawl "https://www.facebook.com/TinyTrouble3/reels/"
uv run python -m fbscrapper crawl "https://www.facebook.com/reel/1168813099459069"
```

Crawl a list (one URL per line), e.g. the 8 targets from the task:

```bash
uv run python -m fbscrapper crawl --file targets.txt
```

| Option | Meaning |
|---|---|
| `--tabs posts reels videos photos` | Which feeds to crawl (default: all) |
| `--fresh` | Discard previous output for these profiles and start over |
| `--max N` | Stop each tab after N items (testing) |
| `--no-media` | Metadata only |
| `--tab-minutes posts=270 reels=120 …` | Wall-clock time box per tab (ends as `limit`, resumable) |
| `--max-videos N` | Download only the newest N videos per profile (metadata, thumbnails, photos for all) |
| `--skip-profile`, `--no-warmup` | Skip the profile/About step or the home-feed warm-up |

**Re-running the same command resumes** where it stopped (finished tabs are skipped,
unfinished ones continue from their checkpoint). Other commands:

```bash
uv run python -m fbscrapper media output/<folder>            # (re)download media only
uv run python -m fbscrapper finalize output/<folder> --reason "..."   # close out a partial crawl
uv run python scripts/validate_output.py output/*/ --hash    # validate output
uv run pytest                                                # unit tests, no network
```

Exit codes: `0` ok · `1` some profile/tab needs a re-run · `2` stopped by a block
signal (do not resume until resolved) · `3` session expired (log in again) ·
`4` daily budget reached (resume later).

Settings live in [src/fbscrapper/config.py](src/fbscrapper/config.py); any field
can be overridden with an `FBS_` environment variable, e.g. `FBS_HEADLESS=true`.

---

## Output

```
output/<profile_id>_<vanity>/          (or <profile_id>/ when there is no vanity)
  profile.json         name, bio, category, location, verified, followers/following/
                       likes/friends/talking-about counts, profile + cover photo, About fields
  posts.jsonl          one post per line
  reels.jsonl          one reel per line
  videos.jsonl         one video per line (exact view counts)
  photos.jsonl         one photo per line
  summary.json         per-tab status and counts, joins, media stats, duration
  state.json           crawl checkpoint (per tab: status, cursor, stalls, recoveries)
  media/
    profile_photo/ cover_photo/ photos/ videos/ thumbnails/   files named by Facebook media id
    manifest.jsonl     every download: status, method, bytes, sha256
```

Example post (real output, trimmed; joined with the reels and videos tabs):

```json
{
  "post_id": "122116387749490732",
  "url": "https://www.facebook.com/reel/2449895505537666/",
  "created_time": 1793748501, "created_at": "2026-11-03T23:28:21+00:00",
  "author_id": "61594721986494", "author_name": "Sophia’s World",
  "text": "Her face said everything 😂 …",
  "media": [{"type": "video", "id": "2449895505537666", "width": 720, "height": 1280,
             "duration_s": 28.049,
             "local_path": "media/videos/2449895505537666.mp4",
             "thumbnail_path": "media/thumbnails/2449895505537666.jpg",
             "streams": {"video_width": 1080, "video_height": 1920,
                         "best_width": 1440, "best_height": 2560, "video_codec": "av01.0.08M.08.0.111"}}],
  "reactions": {"total": 1030270, "by_type": {"like": 519681, "haha": 481262, "love": 25591,
                "care": 2480, "wow": 983, "angry": 184, "sad": 89}},
  "comment_count": 23069, "share_count": 83628, "view_count": 51820936,
  "top_comments": [{"author_id": "…", "author_name": "…", "text": "…"}]
}
```

Schemas are Pydantic models in [src/fbscrapper/models.py](src/fbscrapper/models.py)
and every row is validated before it is written.

---

## How it works

```
 URL ──► resolver ──► profile + About ──► for each tab: posts, reels, videos, photos ──► join ──► media
          │              │                     │                                         │         │
   video → owner    header JSON,          scroll like a person; capture the page's    cross-fill  CDN download,
   share → redirect logged-out meta,      GraphQL pages; parse by connection key;      counts by   ffmpeg merge,
                    About clicks,         append to JSONL; checkpoint every page;      video id    manifest
                    photo viewer          stalls → recovery ladder; resume by cursor
```

| Module | Role |
|---|---|
| [browser.py](src/fbscrapper/browser.py) | Persistent browser session with one fixed identity per account |
| [human.py](src/fbscrapper/human.py), [ratelimit.py](src/fbscrapper/ratelimit.py) | Human-like scrolling, mouse and pauses; navigation gaps, hourly/daily caps, breaks |
| [detect.py](src/fbscrapper/detect.py) | Checkpoint / login / "temporarily blocked" / error-code detection |
| [resolver.py](src/fbscrapper/resolver.py) | Any URL → canonical profile (video links → owner) |
| [profile.py](src/fbscrapper/profile.py) | Profile header, exact counts, About, full-resolution photos |
| [extract.py](src/fbscrapper/extract.py) | Shape-based parsers for posts, reels, videos, photos |
| [feeds.py](src/fbscrapper/feeds.py), [state.py](src/fbscrapper/state.py), [replay.py](src/fbscrapper/replay.py) | Tab crawler, checkpoint, stall ladder, cursor replay |
| [downloader.py](src/fbscrapper/downloader.py) | Media download, merge, verification |
| [cli.py](src/fbscrapper/cli.py) | Command line, run loop, summaries |

---

## Key design decisions

**Python + Playwright, driving a real (headed) Chromium.** Facebook only renders
data after its JavaScript runs and the user scrolls, so a browser is required.
Playwright can read every network response, which lets the crawler use the JSON
Facebook's page itself receives instead of the obfuscated, frequently changing HTML.
Raw HTTP replay of GraphQL alone would be faster but needs session tokens and
produces traffic that looks nothing like a browser, so it is only used inside the
page for resuming (below).

**Read the page's own GraphQL responses, by connection key.** Every feed is a
GraphQL "connection": `timeline_list_feed_units` (posts), `aggregated_fb_shorts`
(reels), `all_videos` (videos), `pageItems` (photos). One extractor walks any
response or embedded page JSON for these keys, including Facebook's streamed
(`@stream` / `@defer`) fragments, so the same code handles every tab and the
first, server-rendered batch. Matching on the connection rather than on query
names survives Facebook renaming queries, and it ignores content the page
preloads for other profiles (the autoplay player and reel viewer both preload
other people's videos).

**The posts feed is the master record; tabs are joined by video id.** Posts carry
the full engagement (reactions with per-type breakdown, comments, shares, top
comments). The reels grid only shows rounded views and the videos tab exact views.
After crawling, reels receive their post's comment/share/reaction counts and both
posts and reels receive the exact view count from the videos tab.

**Exact counts without using the account.** The logged-in page shows "87K
followers"; a logged-out HTTP request for the same URL returns a meta description
with "88,194 followers · 353,681 talking about this" and the location. The crawler
uses that, falling back to the rounded header value.

**Media never touches the account.** Facebook's CDN URLs are signed, so images
and DASH video/audio streams download over plain HTTP with no cookies. Video and
audio are merged losslessly (`ffmpeg -c copy`) and checked against the expected
duration with ffprobe; yt-dlp on the public page URL is the fallback. Videos are
capped at 1080p (short side) to keep the deliverable manageable; the JSON still
records the best resolution Facebook offered. Files are named by media id, so an
item that appears in several tabs is downloaded once.

**Append-only JSONL + a per-page checkpoint.** Items are appended to `<tab>.jsonl`
and de-duplicated by id; a half-written last line after a crash is detected and
trimmed. `state.json` is rewritten atomically after every page, so a crash loses
at most the page in flight.

---

## Staying undetected

The account's safety came first in every decision:

- **One consistent identity per account.** Window size, locale, timezone (matching
  the home IP) and GPU are chosen once and stored in `sessions/<account>/identity.json`;
  a fingerprint that changes between runs on the same account is itself suspicious.
- **Real signals instead of spoofed ones.** `--enable-automation` is dropped and
  `navigator.webdriver` is false; a real window instead of an emulated viewport;
  WebGL runs on the real GPU (through WSLg) instead of Chromium's SwiftShader
  software renderer, a classic bot signal. Result: zero failures on bot.sannysoft.com
  with no JavaScript overrides.
- **Logged in by hand, once.** The code never types credentials; the persistent
  session is reused. If it expires the crawler stops and asks for a manual login.
- **Human pacing.** Scrolls are split into eased wheel ticks with occasional
  scroll-backs and curved mouse movements; pauses are log-normal (median 3 s, with
  occasional 8–15 s "reading" pauses); 8–15 s between page loads; sessions of
  25–40 min followed by 5–15 min breaks; each session starts by browsing the home
  feed; hourly and daily caps (persisted across restarts).
- **Stop at the first sign of trouble.** Checkpoint/login/2FA pages, "You're
  temporarily blocked"-style dialogs, known GraphQL error codes and a missing login
  cookie stop the whole run immediately with a screenshot and incident record. No retries.
- **Fewer requests by design.** Profile links need no extra page visit (the crawl
  opens the profile anyway), exact counts come from a logged-out request, and
  media downloads use no session at all.

Across development and the full crawl of the 8 profiles the account received
zero warnings, checkpoints or blocks.

---

## Complete coverage: stalls and resume

The crawler stops a tab only when Facebook says the feed has ended
(`page_info.has_next_page == false`), not when scrolling "seems done".

**Stall detection and recovery.** When no new data arrives for 6 steps or 45 s,
recovery escalates: nudge (scroll up and back down) ×2 → wait 20 s then 40 s →
**reload the tab and resume from the saved cursor** ×2 → mark the tab `incomplete`
with a reason. Any progress resets the ladder.

**Resume from the exact point, not from the top.** After a crash or a reload the
crawler opens the tab, lets the page make its own first pagination request (so
the session tokens are fresh), and replays that request from inside the page with
the saved cursor, at the same pace as scrolling. Re-scrolling thousands of posts
would take about an hour per 3,000 posts and is itself prone to stalling.

Verified with chaos tests against live Facebook:

| Test | Result |
|---|---|
| `kill -9` at 9 of 16 posts → resume | 16/16, identical to the uninterrupted run |
| `kill -9` at post 93 of a large feed → resume to 180 | 181 posts, 0 duplicates, 0 order inversions, no gap at the boundary |
| All GraphQL blocked for 60 s | Nudges, recovered by itself, same 60 posts as without the outage |
| All GraphQL blocked for 150 s | nudge → wait → reload → 15 cursor replays → 45/45 |

The last test showed why the reload tier matters: after failed requests,
Facebook's page never resumes loading on its own, even when the network is back.

---

## Scaling to thousands of profiles

The single-machine design already has the properties that matter at scale:
idempotent jobs, per-page checkpoints, resumable cursors, and media downloads
that need no account. To go from 8 profiles to thousands, and from hundreds of
posts to tens of thousands per profile:

1. **Job queue.** Each `(profile, tab)` becomes a job in a queue (Redis/SQS).
   Jobs are idempotent: a worker that dies leaves a checkpoint and another worker
   resumes it.
2. **Workers = one browser + one account + one sticky residential proxy.** An
   account always uses the same proxy, region-matched timezone and stored identity.
   Workers run in containers with a virtual display (headed Chromium under Xvfb),
   and scale horizontally with the account pool.
3. **Account pool with health scoring.** Per-account budgets (already persisted),
   automatic quarantine on soft signals, retirement on hard signals, and a scheduler
   that spreads one profile's work across accounts and days instead of hammering
   one session.
4. **Checkpoints in a database.** `state.json` moves to Postgres (one row per
   profile×tab with cursor, status, counts), so any worker can resume any job.
   A 50,000-post profile is just many resumable sessions.
5. **Media as a separate pipeline.** Downloads need no account, so they go to
   their own queue and workers, run right after each page (CDN URLs expire),
   write to object storage (S3) keyed by media id, and keep the manifest in the database.
6. **Storage.** JSONL streams to object storage and is loaded into
   Postgres/ClickHouse/BigQuery; media id-addressing deduplicates across profiles.
7. **Incremental re-crawls.** Feeds are newest-first, so a re-crawl can stop
   after N consecutive already-known posts instead of walking the whole history.
8. **Monitoring.** Items/hour, stall rate, recovery tiers used and block signals
   per account and proxy; alert on anomalies. Schema drift is caught by the fixture
   tests (saved real responses) and by a sudden drop in parsed items per page.

---

## Testing

- **137 unit tests** (`uv run pytest`), no network: URL parsing (all 8 targets plus
  video, share and mobile variants), parsers against saved real Facebook responses
  (scrubbed of the crawling account's identity), stall ladder with a simulated clock,
  rate limiter over simulated hours, block detection, JSONL crash repair, downloader
  retries/expiry/merge with generated clips.
- **Chaos tests** (live): `kill -9` and resume; GraphQL outages via
  [tests/chaos/block_graphql.py](tests/chaos/block_graphql.py).
- **Output validation**: [scripts/validate_output.py](scripts/validate_output.py)
  checks schemas, duplicates, that every `local_path` exists, sha256 of every file,
  and tab statuses.
- Fixtures are scrubbed with [scripts/scrub_fixtures.py](scripts/scrub_fixtures.py)
  (`--check` before committing).

---

## Results for the 8 target profiles

<!-- RESULTS -->
Crawled 2–3 December 2026 from one dedicated account on a home connection.
All folders pass `scripts/validate_output.py --hash` (schemas, no duplicates,
every linked file present, sha256 verified for all 3,651 media files).

| Profile | Followers (exact) | Posts | Reels | Videos | Photos | Media files | Size | Posts span |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| Tiny Trouble (`TinyTrouble3`) | 88,458 | 16 | 15 | 15 | 3 | 33 | 69 MB | 2026-11-21 → 11-30 |
| Sophia’s World (`digitalsophiaaa`) | 448,506 | 155 | 153 | 153 | 14 | 320 | 733 MB | 2026-10-04 → 12-02 |
| จ๋อเว้ยเห้ย (`61596767847159`) | 38,107 | 36 | 33 | 32 | 4 | 70 | 525 MB | 2026-11-18 → 12-02 |
| Alexander Blake (`Alexander.Blake5p`) | 53,338 | 78 | 56 | 56 | 23 | 135 | 289 MB | 2026-10-20 → 12-02 |
| Grand Nova Spring (`61596822062123`) | 452,910 | 20 | 20 | 20 | 1 | 41 | 36 MB | 2026-11-24 → 12-02 |
| Alexander Nazarov Film Archive (`alexnazarovfilm`) | 946,274 | 358 | 350 | 350 | 24 | 724 | 2.0 GB | 2023-06-15 → 2026-11-27 |
| VĖLIA LABS (`61595419017309`) | 888,949 | 37 | 36 | 36 | 1 | 73 | 198 MB | 2026-10-12 → 12-02 |
| Johnny Valentine (`100046911284829`) **partial** | 8,073,789 | 1,955 | – | – | – | 2,255 | 3.9 GB | 2026-09-08 → 12-03 |
| **Total** | | **2,655** | **663** | **662** | **70** | **3,651** | **7.7 GB** | |

- **7 of 8 profiles are complete:** every tab ended on Facebook's own
  `has_next_page: false`, not on a timeout. Every reel was joined to its timeline
  post (comments, shares, reactions) and all but one got an exact view count from
  the videos tab (that one reel is not listed in the videos tab).
- **Johnny Valentine is partial, by decision.** He posts about every 45 minutes
  (~30 posts/day, verified: distinct posts, no duplicates), so his full history is
  tens of thousands of posts. At the safe pace and within the daily scroll budget
  that is days of crawling and 60+ GB of video, beyond the deadline. We crawled his
  profile, About and **1,955 posts back to 2026-09-08** (all with text, timestamps,
  reactions by type, comments, shares), downloaded all 1,014 photos and 941 video
  thumbnails and the **newest 300 videos**; his reels/videos/photos tabs were not
  started. The crawl is checkpointed: `fbscrapper crawl <his URL>` continues from
  post 1,955. Nothing here is a crawler failure: every component that would finish
  him is the same one that completed the other seven.
- **Recovery in the real run:** 3 stalls, each fixed by a nudge; one 30 s
  navigation timeout (which led to the retry/isolation fix) resumed from the
  checkpoint with no data lost; zero block or checkpoint signals.

---

## Known limitations

- **Needs a logged-in account.** Logged out, Facebook shows a login wall and loads
  no feed data; only the first page (embedded in the HTML) and the meta counts
  are available.
- **Comments:** only the top comments Facebook sends with the feed (up to 20 per
  post) plus total counts. Full threads would multiply requests per post.
- **Photos tab:** the profile's uploads. Albums and "photos of" (tagged) are not
  crawled separately; photos posted in posts carry their captions and timestamps.
- **Reel engagement** comes from the matching timeline post. A reel that was never
  posted to the timeline keeps only its reactions and rounded view count.
- **Exact view counts** exist only for items listed in the videos tab.
- **Not captured:** stories, highlights, live broadcasts, events, check-ins, reviews text.
- **Video quality** is capped at 1080p by choice (configurable); the best
  available resolution is recorded in the JSON.
- **CDN URLs expire** after a few days. Media is downloaded right after each crawl;
  `fbscrapper media` can retry later, with yt-dlp as the fallback for videos.
- **English UI assumed** for the few places that parse display text (count labels).
- **Facebook changes.** Parsing is shape-based and tested against real responses,
  but a GraphQL schema change can still require parser updates.
- **Very high-volume profiles are time-boxed.** See Johnny Valentine above;
  `--tab-minutes` and `--max-videos` bound a crawl, and it can be resumed later.
- **Cursor-replay mode is quieter than scrolling.** After a resume the page keeps
  fetching feed pages while the visible page only gets occasional mouse movement.
  A small real scroll every few replays would make that activity look more natural
  (planned improvement).
- **One account, one IP.** Built and tested with a single dedicated account on a
  home connection; the pacing is deliberately conservative.
