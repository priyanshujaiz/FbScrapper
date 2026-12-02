"""Central settings. Override any field via env vars prefixed FBS_ (or a .env file)."""
from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FBS_", env_file=".env", extra="ignore")

    # --- session / browser ---
    session: str = "burner"
    sessions_dir: Path = ROOT / "sessions"
    headless: bool = False
    timezone: str = "Asia/Kolkata"   # must match the home IP
    locale: str = "en-US"
    use_host_gpu: bool = True        # WSLg: route WebGL through the real GPU (D3D12), not SwiftShader
    gpu_adapter: str = "Intel"       # pinned so the WebGL renderer is identical every run

    # --- pacing: "balanced" profile ---
    scroll_pause_median: float = 3.0   # seconds; log-normal around this
    scroll_pause_sigma: float = 0.35
    scroll_pause_min: float = 1.5
    scroll_pause_max: float = 20.0
    read_pause_prob: float = 0.07      # chance of a longer "reading" pause
    read_pause_range: tuple[float, float] = (8.0, 15.0)
    nav_gap_range: tuple[float, float] = (8.0, 15.0)   # min gap between page navigations
    session_minutes_range: tuple[float, float] = (25.0, 40.0)
    break_minutes_range: tuple[float, float] = (5.0, 15.0)
    max_navigations_per_hour: int = 120
    max_scrolls_per_hour: int = 1000
    max_scrolls_per_day: int = 8000
    warmup_seconds_range: tuple[float, float] = (20.0, 40.0)

    @property
    def session_dir(self) -> Path:
        return self.sessions_dir / self.session
