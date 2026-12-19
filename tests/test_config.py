"""Tests for advocu.cli.config."""

import os
import stat

from advocu.cli.config import Config
from advocu.cli.config import config_dir


def test_config_profiles_and_permissions(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVOCU_CONFIG_DIR", str(tmp_path / "cfg"))
    assert config_dir() == tmp_path / "cfg"

    cfg = Config()
    assert cfg.active_profile == "default"
    assert cfg.profiles() == []

    cfg.set("default", "token", "secret-token")
    cfg.set("default", "community", "gde")
    assert stat.S_IMODE(os.stat(cfg.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(cfg.directory).st_mode) == 0o700

    cfg.set("other", "token", "other-token")
    cfg.activate("other")
    assert cfg.active_profile == "other"
    assert cfg.get("other", "token") == "other-token"
    assert cfg.items("other") == {"token": "other-token"}

    assert cfg.unset("other", "token") is True
    assert cfg.unset("other", "token") is False
    assert "other" not in cfg.profiles()

    cfg.set("temp", "format", "json")
    cfg.activate("temp")
    assert cfg.delete_profile("temp") is True
    assert cfg.delete_profile("temp") is False
    assert cfg.active_profile == "default"
