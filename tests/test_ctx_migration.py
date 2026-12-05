"""One-time move of the old 32k context default to 16k (settings key ctx_v2)."""
import json
import os
import sys

import pytest


@pytest.fixture
def app_mod(tmp_path, monkeypatch):
    saved = (sys.stdout, sys.stderr, os.getcwd())
    try:
        import app
    finally:
        sys.stdout, sys.stderr = saved[0], saved[1]
        os.chdir(saved[2])
    monkeypatch.setattr(app, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    return app


def write(app_mod, data):
    with open(app_mod.SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)


def api(app_mod):
    a = app_mod.Api.__new__(app_mod.Api)
    a._settings = app_mod.load_settings()
    return a


def test_old_32k_moves_to_16k_once(app_mod):
    write(app_mod, {"num_ctx": 32768, "ollama_model": "qwen2.5:14b"})
    s = app_mod.load_settings()
    assert s["num_ctx"] == 16384 and s["ctx_v2"] is True


def test_other_old_values_are_kept(app_mod):
    write(app_mod, {"num_ctx": 8192})
    s = app_mod.load_settings()
    assert s["num_ctx"] == 8192 and s["ctx_v2"] is True


def test_a_later_32k_choice_is_kept(app_mod):
    write(app_mod, {"num_ctx": 32768, "ollama_model": "qwen2.5:14b"})
    a = api(app_mod)
    assert a._settings["num_ctx"] == 16384
    a.save_settings({**a._settings, "num_ctx": 32768})  # the user picks 32k (the JS sends the whole object)
    saved = json.load(open(app_mod.SETTINGS_FILE, encoding="utf-8"))
    assert saved["num_ctx"] == 32768 and saved["ctx_v2"] is True
    assert app_mod.load_settings()["num_ctx"] == 32768, "not moved again on the next start"


def test_save_keeps_ctx_v2_even_if_the_page_sends_false(app_mod):
    write(app_mod, {})
    a = api(app_mod)
    a.save_settings({"ctx_v2": False, "clip_min": 30})
    assert a._settings["ctx_v2"] is True


def test_migration_is_written_to_disk_at_start(app_mod):
    write(app_mod, {"num_ctx": 32768})
    a = api(app_mod)
    assert app_mod.persist_ctx_migration(a._settings) is True
    app_mod.save_settings_file(a._settings)
    assert json.load(open(app_mod.SETTINGS_FILE, encoding="utf-8"))["num_ctx"] == 16384
    assert app_mod.persist_ctx_migration(a._settings) is False, "already on disk: nothing to write"


def test_init_saves_the_migration(app_mod, monkeypatch):
    write(app_mod, {"num_ctx": 32768, "model_migrated": True})
    a = api(app_mod)
    for name in ("_logos", "_music", "_channel"):
        monkeypatch.setattr(app_mod.Api, name, lambda self: [])
    monkeypatch.setattr(app_mod.style_mod, "load_presets", lambda: {})
    monkeypatch.setattr(app_mod.style_mod, "list_fonts", lambda: [])
    a.init()
    assert json.load(open(app_mod.SETTINGS_FILE, encoding="utf-8")) ["num_ctx"] == 16384


def test_fresh_install_gets_16k(app_mod):
    assert not os.path.exists(app_mod.SETTINGS_FILE)
    s = app_mod.load_settings()
    assert s["num_ctx"] == 16384 and s["ctx_v2"] is True
