"""Browser session: one persistent, consistent identity per account.

- Persistent Chromium profile in sessions/<name>/ (cookies survive restarts).
- Identity (window size, locale, timezone) is chosen once and stored in
  sessions/<name>/identity.json; never re-randomised for the same account.
- No --enable-automation, AutomationControlled disabled, real GPU for WebGL
  (WSLg D3D12) instead of the SwiftShader software renderer.
- Never logs in by itself: if the session is gone it raises SessionExpired.
"""
from __future__ import annotations

import json
import logging
import os
import random
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator

from playwright.sync_api import BrowserContext, Page, Response, sync_playwright

from . import detect
from .config import Settings
from .human import Human
from .ratelimit import RateLimiter

log = logging.getLogger(__name__)

COMMON_WINDOWS = [(1366, 768), (1440, 900), (1536, 864), (1600, 900), (1920, 1080)]


class SessionExpired(RuntimeError):
    pass


def load_or_create_identity(session_dir: Path, s: Settings, rng: random.Random | None = None) -> dict:
    path = session_dir / "identity.json"
    if path.exists():
        return json.loads(path.read_text())
    rng = rng or random.Random()
    # An existing (already logged-in) profile keeps the size it was created with.
    w, h = (1366, 768) if (session_dir / "Default").exists() else rng.choice(COMMON_WINDOWS)
    ident = {"window": [w, h], "locale": s.locale, "timezone": s.timezone,
             "gpu_adapter": s.gpu_adapter,
             "created": datetime.now().isoformat(timespec="seconds")}
    session_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ident, indent=2))
    return ident


def launch_args(ident: dict, s: Settings) -> tuple[list[str], dict[str, str]]:
    w, h = ident["window"]
    args = ["--disable-blink-features=AutomationControlled", f"--window-size={w},{h}",
            f"--lang={ident['locale']}"]
    env = dict(os.environ)
    if s.use_host_gpu and Path("/dev/dxg").exists():   # WSL2 GPU bridge
        args += ["--ignore-gpu-blocklist", "--use-angle=gl"]
        env.update(GALLIUM_DRIVER="d3d12",
                   LD_LIBRARY_PATH=f"/usr/lib/wsl/lib:{env.get('LD_LIBRARY_PATH', '')}")
        # Pin the adapter: laptops expose iGPU + dGPU and the default can flip between runs.
        adapter = ident.get("gpu_adapter") or s.gpu_adapter
        if adapter:
            env["MESA_D3D12_DEFAULT_ADAPTER_NAME"] = adapter
    return args, env


@dataclass
class Session:
    ctx: BrowserContext
    page: Page
    human: Human
    limiter: RateLimiter
    settings: Settings
    soft_signals: int = 0
    hard_signal: detect.Signal | None = None

    def check(self) -> detect.Signal | None:
        """Run the block detector. Raises BlockedError on a hard signal."""
        if self.hard_signal:
            self._incident(self.hard_signal)
            raise detect.BlockedError(self.hard_signal)
        sig = detect.check_page(self.page)
        if sig and sig.severity is detect.Severity.HARD:
            self._incident(sig)
            raise detect.BlockedError(sig)
        return sig

    def _incident(self, sig: detect.Signal) -> None:
        d = self.settings.session_dir / "incidents"
        d.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        try:
            self.page.screenshot(path=str(d / f"{stamp}.png"))
        except Exception:
            pass
        (d / f"{stamp}.json").write_text(json.dumps(
            {"reason": sig.reason, "evidence": sig.evidence, "url": self.page.url}, indent=2))
        log.error("HARD STOP: %s (%s) - incident saved to %s", sig.reason, sig.evidence[:80], d)


@contextmanager
def open_session(settings: Settings | None = None, *, require_login: bool = True) -> Iterator[Session]:
    s = settings or Settings()
    sdir = s.session_dir
    ident = load_or_create_identity(sdir, s)
    args, env = launch_args(ident, s)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(sdir), headless=s.headless, args=args, env=env,
            ignore_default_args=["--enable-automation"],
            no_viewport=True, locale=ident["locale"], timezone_id=ident["timezone"],
        )
        limiter = RateLimiter(s, budget_file=sdir / "budget.json")
        try:
            if require_login and detect.check_cookies(ctx):
                raise SessionExpired(
                    f"session '{s.session}' is not logged in. Run: "
                    f"uv run python scripts/recon.py --session {s.session} login")
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            sess = Session(ctx, page, Human(page, s, limiter), limiter, s)

            def on_response(resp: Response) -> None:
                if "/api/graphql" not in resp.url:
                    return
                try:
                    sig = detect.check_graphql(resp.text())
                except Exception:
                    return
                if sig and sig.severity is detect.Severity.HARD:
                    sess.hard_signal = sig
                elif sig:
                    sess.soft_signals += 1
                    log.warning("soft signal: %s", sig.reason)

            page.on("response", on_response)
            yield sess
        finally:
            limiter.close()
            ctx.close()
