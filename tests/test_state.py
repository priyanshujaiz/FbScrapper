import json
from urllib.parse import parse_qsl

from fbscrapper.replay import Template
from fbscrapper.state import Action, CrawlState, StallDetector, StallPolicy


def test_state_roundtrip_and_atomic(tmp_path):
    s = CrawlState.load(tmp_path)
    t = s.tab("posts")
    t.end_cursor, t.items, t.status = "CUR", 42, "running"
    t.recoveries["nudge"] = 1
    s.save()
    assert not list(tmp_path.glob("*.tmp"))
    s2 = CrawlState.load(tmp_path)
    assert s2.tab("posts").end_cursor == "CUR" and s2.tab("posts").items == 42
    assert s2.tab("posts").recoveries == {"nudge": 1}


def test_corrupt_state_is_set_aside(tmp_path):
    (tmp_path / "state.json").write_text("{not json")
    s = CrawlState.load(tmp_path)
    assert s.tabs == {} and (tmp_path / "state.json.corrupt").exists()


def run(det, steps, start=0.0, dt=4.0):
    out, now = [], start
    for progressed in steps:
        now += dt
        out.append(det.observe(progressed, now))
    return out


def test_progress_never_triggers():
    det = StallDetector(StallPolicy(idle_steps=3))
    assert set(run(det, [True] * 50)) == {Action.NONE}


def test_ladder_escalates_in_order():
    det = StallDetector(StallPolicy(idle_steps=3, idle_seconds=1e9, nudges=2, waits=2, reloads=1))
    actions = [a for a in run(det, [False] * 30) if a is not Action.NONE]
    assert actions[:6] == [Action.NUDGE, Action.NUDGE, Action.WAIT, Action.WAIT, Action.RELOAD, Action.GIVE_UP]
    assert det.episodes == 1


def test_progress_resets_ladder():
    det = StallDetector(StallPolicy(idle_steps=3, idle_seconds=1e9))
    a = [x for x in run(det, [False] * 3 + [True] + [False] * 3) if x is not Action.NONE]
    assert a == [Action.NUDGE, Action.NUDGE]     # second episode starts from tier 1 again
    assert det.episodes == 2


def test_time_based_trigger():
    det = StallDetector(StallPolicy(idle_steps=1000, idle_seconds=45))
    acts = run(det, [False] * 20, dt=5.0)
    assert Action.NUDGE in acts and acts.index(Action.NUDGE) == 8     # 45s / 5s


def test_wait_backoff_doubles():
    det = StallDetector(StallPolicy(idle_steps=1, idle_seconds=1e9, nudges=0, waits=3, wait_base_s=20))
    secs, now = [], 0.0
    for _ in range(3):
        now += 4
        assert det.observe(False, now) is Action.WAIT
        secs.append(det.wait_seconds())
    assert secs == [20, 40, 80]


BODY = ("av=1&__user=1&__a=1&__req=1f&fb_dtsg=TOKEN&lsd=L&doc_id=123&"
        "fb_api_req_friendly_name=ProfileCometTimelineFeedRefetchQuery&"
        "variables=" + json.dumps({"count": 3, "cursor": "OLD", "id": "61596937344919"}))


def test_template_replaces_cursor_and_counts_req():
    t = Template.from_request(BODY, {"x-fb-lsd": "L", "x-asbd-id": "1", "cookie": "secret", "user-agent": "x"})
    assert set(t.headers) == {"x-fb-lsd", "x-asbd-id"}            # no cookies/ua copied
    f1 = dict(parse_qsl(t.build("NEW1")))
    f2 = dict(parse_qsl(t.build("NEW2")))
    assert json.loads(f1["variables"])["cursor"] == "NEW1"
    assert json.loads(f1["variables"])["id"] == "61596937344919"   # rest untouched
    assert f1["fb_dtsg"] == "TOKEN" and f1["doc_id"] == "123"
    assert (f1["__req"], f2["__req"]) == ("1g", "1h")             # base-36 increment


def test_template_rejects_non_paginated():
    assert Template.from_request("doc_id=1&variables=" + json.dumps({"id": "1"}), {}) is None
    assert Template.from_request("variables=notjson", {}) is None
