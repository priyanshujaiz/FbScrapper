"""Crawl checkpoint (state.json) and the stall detector.

state.json is rewritten atomically after every processed page, so a crash
(even kill -9) loses at most the page in flight; the JSONL files are the source
of truth for items and the checkpoint holds the continuation cursor.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from .models import utcnow
from .storage import write_json_atomic


@dataclass
class TabState:
    status: str = "pending"          # pending | running | complete | incomplete | limit
    end_cursor: str | None = None    # continuation point (last processed page)
    items: int = 0
    pages: int = 0
    scrolls: int = 0
    replays: int = 0                 # pages fetched by cursor replay
    stalls: int = 0                  # stall episodes detected
    recoveries: dict[str, int] = field(default_factory=dict)   # action -> count
    runs: int = 0                    # how many times this tab was (re)started
    reason: str | None = None
    updated_at: str = field(default_factory=utcnow)


class CrawlState:
    def __init__(self, path: Path, data: dict[str, Any] | None = None):
        self.path = path
        data = data or {}
        self.profile: dict[str, Any] = data.get("profile", {})
        self.tabs: dict[str, TabState] = {k: TabState(**v) for k, v in data.get("tabs", {}).items()}
        self.created_at: str = data.get("created_at", utcnow())

    @classmethod
    def load(cls, out_dir: Path) -> "CrawlState":
        p = out_dir / "state.json"
        if p.exists():
            try:
                return cls(p, json.loads(p.read_text(encoding="utf-8")))
            except (ValueError, TypeError):
                p.replace(p.with_suffix(".json.corrupt"))
        return cls(p)

    def tab(self, name: str) -> TabState:
        return self.tabs.setdefault(name, TabState())

    def save(self) -> None:
        for t in self.tabs.values():
            t.updated_at = utcnow()
        write_json_atomic(self.path, {
            "profile": self.profile, "created_at": self.created_at, "updated_at": utcnow(),
            "tabs": {k: asdict(v) for k, v in self.tabs.items()},
        })


# ------------------------------------------------------------------ stall detection
class Action(str, Enum):
    NONE = "none"
    NUDGE = "nudge"        # tier 1: scroll up a bit and back down
    WAIT = "wait"          # tier 2: back off (increasing)
    RELOAD = "reload"      # tier 3: reload the tab, resume by cursor
    GIVE_UP = "give_up"    # mark the tab incomplete


@dataclass
class StallPolicy:
    idle_steps: int = 6          # steps (scrolls/replays) without progress before acting
    idle_seconds: float = 45.0   # ...or this long without progress
    nudges: int = 2
    waits: int = 2
    wait_base_s: float = 20.0    # 20s, 40s, ...
    reloads: int = 2


class StallDetector:
    """Feed it one observation per step; it escalates nudge -> wait -> reload -> give up.
    Any progress resets the ladder. Pure (clock passed in) so it can be unit tested."""

    def __init__(self, policy: StallPolicy | None = None, now: float = 0.0):
        self.p = policy or StallPolicy()
        self.reset(now)
        self.episodes = 0

    def reset(self, now: float) -> None:
        self.idle = 0
        self.last_progress = now
        self.used = {Action.NUDGE: 0, Action.WAIT: 0, Action.RELOAD: 0}
        self.in_episode = False

    def observe(self, progressed: bool, now: float) -> Action:
        if progressed:
            self.reset(now)
            return Action.NONE
        self.idle += 1
        if self.idle < self.p.idle_steps and now - self.last_progress < self.p.idle_seconds:
            return Action.NONE
        if not self.in_episode:
            self.in_episode = True
            self.episodes += 1
        self.idle = 0                       # give each recovery action a fresh window
        self.last_progress = now
        for action, limit in ((Action.NUDGE, self.p.nudges), (Action.WAIT, self.p.waits),
                              (Action.RELOAD, self.p.reloads)):
            if self.used[action] < limit:
                self.used[action] += 1
                return action
        return Action.GIVE_UP

    def wait_seconds(self) -> float:
        return self.p.wait_base_s * (2 ** max(0, self.used[Action.WAIT] - 1))
