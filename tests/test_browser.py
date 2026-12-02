import random

from fbscrapper.browser import load_or_create_identity, launch_args
from fbscrapper.config import Settings


def test_identity_is_stable(tmp_path):
    s = Settings()
    a = load_or_create_identity(tmp_path, s, random.Random(1))
    b = load_or_create_identity(tmp_path, s, random.Random(999))
    assert a == b
    assert a["timezone"] == "Asia/Kolkata"


def test_existing_profile_keeps_login_size(tmp_path):
    (tmp_path / "Default").mkdir()
    assert load_or_create_identity(tmp_path, Settings())["window"] == [1366, 768]


def test_gpu_adapter_pinned_from_identity(monkeypatch):
    monkeypatch.setattr("fbscrapper.browser.Path.exists", lambda self: True)
    _, env = launch_args({"window": [1366, 768], "locale": "en-US", "gpu_adapter": "Intel"}, Settings())
    assert env["MESA_D3D12_DEFAULT_ADAPTER_NAME"] == "Intel"
    assert env["GALLIUM_DRIVER"] == "d3d12"


def test_launch_args_hide_automation():
    args, _ = launch_args({"window": [1366, 768], "locale": "en-US"}, Settings())
    assert "--disable-blink-features=AutomationControlled" in args
    assert "--window-size=1366,768" in args
