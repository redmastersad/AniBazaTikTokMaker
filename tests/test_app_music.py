"""Background music of the window: Api.app_music reads the first audio file of Assets/AppMusic."""
import base64
import os
import sys

import pytest


@pytest.fixture
def app_mod():
    saved = (sys.stdout, sys.stderr, os.getcwd())
    try:
        import app
    finally:
        sys.stdout, sys.stderr = saved[0], saved[1]
        os.chdir(saved[2])
    return app


def _api(app_mod):
    return app_mod.Api.__new__(app_mod.Api)


def test_no_folder_means_no_music(app_mod, tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "APP_DIR", str(tmp_path))
    assert _api(app_mod).app_music() is None


def test_first_audio_file_is_returned_as_data_uri(app_mod, tmp_path, monkeypatch):
    folder = tmp_path / "Assets" / "AppMusic"
    folder.mkdir(parents=True)
    (folder / "readme.txt").write_text("not audio")
    (folder / "b.mp3").write_bytes(b"BBB")
    (folder / "a трек.m4a").write_bytes(b"AAA")
    monkeypatch.setattr(app_mod, "APP_DIR", str(tmp_path))
    m = _api(app_mod).app_music()
    assert m["name"] == "a трек"
    assert m["uri"].startswith("data:audio/mp4;base64,")
    assert base64.b64decode(m["uri"].split(",", 1)[1]) == b"AAA"


def test_music_setting_defaults_on(app_mod):
    assert app_mod.DEFAULT_SETTINGS["app_music"] is True
    assert 0 < app_mod.DEFAULT_SETTINGS["app_music_volume"] <= 1
