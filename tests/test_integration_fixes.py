"""Regression tests for the code-review findings of the integration branch (no real Ollama, Whisper or ffmpeg)."""
import io
import os
import sys
import threading
import zipfile
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import analyzer  # noqa: E402
import main  # noqa: E402
import review  # noqa: E402
import updater  # noqa: E402
from test_review_moments import AI, WORDS, _make_clip, api, env, run_in_thread, wait_for  # noqa: E402,F401
from video_editor import Cancelled  # noqa: E402


# ------------------------------------------------------------------ re-render without a transcript
def test_rerender_of_a_clip_without_subtitles_renders_with_empty_words(env):
    entry = _make_clip(env)
    review.save_job_cache(env.video, [], AI, "sig", "done")           # only own timecodes, subtitles hidden
    new = main.rerender_clip(entry, env.out, 12.0, 30.0, "T")
    assert env.transcribe.call_count == 0
    assert env.ass.call_args.args[0] == []                             # words_data is [], not None
    assert env.format.call_args.args[2] == [(12.0, 30.0)]
    assert new["file"] == "Старый.mp4"


def test_rerender_keeps_an_empty_overlay_unless_the_title_changes(env):
    entry = dict(_make_clip(env), title="Свой момент", overlay="")      # untitled own moment
    review.save_job_cache(env.video, WORDS, AI, "sig", "done")
    first = main.rerender_clip(entry, env.out, 12.0, 30.0, "Свой момент")
    assert env.ass.call_args.kwargs["title"] == ""                     # nothing burned in
    assert first["overlay"] == ""
    main.rerender_clip(first, env.out, 12.0, 30.0, "Новое имя")
    assert env.ass.call_args.kwargs["title"] == "Новое имя"            # a changed title is shown


# ------------------------------------------------------------------ updater
def test_git_worktree_with_a_dot_git_file_is_a_developer_copy(tmp_path, monkeypatch):
    (tmp_path / ".git").write_text("gitdir: /somewhere/.git/worktrees/x")     # in a worktree .git is a file
    monkeypatch.setattr(updater, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(updater, "VERSION_FILE", str(tmp_path / "version.txt"))
    monkeypatch.delenv("ANIBAZA_NO_UPDATE", raising=False)

    def boom(*a, **k):
        raise AssertionError("a developer copy must not reach GitHub")
    monkeypatch.setattr(updater, "remote_version", boom)
    assert updater.update_available()[0] is False
    assert updater.main() == 0


def test_update_never_touches_app_music(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(updater, "VERSION_FILE", str(tmp_path / "version.txt"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("repo-sha/Assets/AppMusic/theme.mp3", b"zzz")
        z.writestr("repo-sha/newfile.py", b"print(1)")
    resp = mock.MagicMock()
    resp.__enter__.return_value.read.return_value = buf.getvalue()
    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda *a, **k: resp)
    changed = updater.apply_update("a" * 40)
    assert changed == ["newfile.py"]
    assert not (tmp_path / "Assets").exists()


# ------------------------------------------------------------------ own moment with an empty title
def test_manual_moment_with_empty_title_burns_nothing_in():
    rows = [{"id": None, "include": True, "title": "", "start": 5, "end": 40}]
    h = review.apply_edits([], rows)[0]
    assert h["title"] == "Свой момент" and h["overlay"] == ""
    named = review.apply_edits([], [dict(rows[0], title="Мой")])[0]
    assert named["title"] == named["overlay"] == "Мой"


def test_empty_overlay_reaches_the_subtitles_as_empty_title_and_hook(env, tmp_path):
    h = review.apply_edits([], [{"id": None, "include": True, "title": "", "start": 10, "end": 40}])[0]
    main.render_clip(env.video, str(tmp_path / "o.mp4"), [dict(w) for w in WORDS], h, main.normalize_style(None),
                     dict(main.DEFAULT_OPTIONS), tmp_dir=str(tmp_path))
    kw = env.ass.call_args.kwargs
    assert kw["title"] == "" and not kw["hook"]


# ------------------------------------------------------------------ two renders, one title
def test_parallel_renders_with_the_same_title_do_not_overwrite_each_other(env):
    env.find.side_effect = lambda *a, **k: [dict(AI[0])]
    real = env.format.side_effect

    def slow(*a, **k):
        threading.Event().wait(0.1)      # long enough for the other thread to pick its name
        return real(*a, **k)
    env.format.side_effect = slow
    video2 = os.path.join(os.path.dirname(env.video), "Show - 06.mkv")    # another episode: its own caches
    with open(video2, "wb") as f:
        f.write(b"y" * 100)
    results = [run_in_thread(main.process_video, v, env.out, options={"review_moments": False}) for v in (env.video, video2)]
    for t, _ in results:
        t.join(10)
    assert all("error" not in box for _, box in results), results
    files = {f for _, box in results for f in box["result"]}
    assert len(files) == 2 and all(os.path.exists(f) for f in files)
    assert len(main.read_clips_index(env.out)) == 2


# ------------------------------------------------------------------ clips.json busy
def test_write_clips_index_retries_a_busy_file(tmp_path, monkeypatch):
    real, fails = os.replace, {"n": 2}

    def flaky(src, dst):
        if fails["n"]:
            fails["n"] -= 1
            raise PermissionError(32, "busy")
        return real(src, dst)
    monkeypatch.setattr(main.os, "replace", flaky)
    monkeypatch.setattr(main.time, "sleep", lambda s: None)
    main.write_clips_index(str(tmp_path), [{"file": "a.mp4"}])
    assert main.read_clips_index(str(tmp_path)) == [{"file": "a.mp4"}]
    monkeypatch.setattr(main.os, "replace", mock.Mock(side_effect=PermissionError(32, "busy")))
    with pytest.raises(PermissionError):
        main.write_clips_index(str(tmp_path), [])


# ------------------------------------------------------------------ job cache scan survives a vanishing file
def test_find_source_path_survives_a_cache_file_vanishing(env, monkeypatch):
    review.save_job_cache(env.video, WORDS, AI, "s", "done")
    real = os.path.getmtime
    seen = {"n": 0}

    def flaky(p):
        if str(p).endswith(".json"):
            seen["n"] += 1
            raise FileNotFoundError(p)
        return real(p)
    monkeypatch.setattr(review.os.path, "getmtime", flaky)
    assert review.find_source_path(os.path.basename(env.video)) == env.video
    assert seen["n"]


# ------------------------------------------------------------------ models
def test_migrate_llama_to_the_best_installed_qwen():
    m = analyzer.migrate_default_model
    assert m("llama3.1", ["llama3.1:latest", "qwen-uncensored:latest", "qwen3.5:27b"]) == "qwen-uncensored"
    assert m("llama3.1:latest", ["llama3.1:latest", "qwen3.5:27b"]) == "qwen3.5:27b"
    assert m("llama3.1", ["llama3.1", "qwen2.5:14b", "qwen3:8b"]) == "qwen2.5:14b"
    assert m("llama3.1", ["llama3.1", "qwen3:8b"]) == "qwen3:8b"
    assert m("llama3.1", ["llama3.1", "mistral"]) == "llama3.1"          # no Qwen: stays
    assert m("mistral", ["qwen3.5:27b"]) == "mistral"                    # only llama3.1 users are moved


def test_effective_model_matches_resolve_model():
    inst = ["qwen3.5:27b", "llama3.1:latest"]
    assert analyzer.effective_model("qwen-uncensored", inst) == "qwen3.5:27b"
    assert analyzer.effective_model("llama3.1", inst) == "llama3.1"
    assert analyzer.effective_model("x", []) is None
    for name in ("qwen-uncensored", "llama3.1", "nope"):
        assert analyzer.effective_model(name, inst) == analyzer.resolve_model(name, inst)


def test_api_system_reports_the_model_that_will_really_run(api):
    api._sys = mock.Mock(get=lambda: {"gpu": None, "ollama": {"ok": True, "models": ["qwen3.5:27b"]}})
    api._settings["ollama_model"] = "qwen-uncensored"
    assert api.system()["model_effective"] == "qwen3.5:27b"
    api._sys = mock.Mock(get=lambda: {"gpu": None, "ollama": {"ok": False, "models": []}})
    assert api.system()["model_effective"] is None


def test_migrate_model_setting_skips_ollama_once_migrated(monkeypatch):
    import app
    boom = mock.Mock(side_effect=AssertionError("no /api/tags call after migration"))
    monkeypatch.setitem(sys.modules, "httpx", mock.Mock(get=boom))
    assert app.migrate_model_setting({"model_migrated": True, "ollama_model": "llama3.1"}) is False
    boom.assert_not_called()


# ------------------------------------------------------------------ cancellable re-render and updates
def _api_with_clip(api):
    out = api._settings["out_dir"]
    open(os.path.join(out, "a.mp4"), "wb").write(b"v")
    main.write_clips_index(out, [{"file": "a.mp4", "title": "t", "start": 1, "end": 30}])
    api._settings.update({"music": "", "style": {}, "remove_silence": True})
    return api


def test_rerender_can_be_cancelled(api, monkeypatch):
    import app
    api = _api_with_clip(api)
    started = threading.Event()

    def fake_render(entry, out, s, e, title, cancel=None, **kw):
        started.set()
        while not cancel.is_set():
            threading.Event().wait(0.01)
        raise Cancelled()
    monkeypatch.setattr(app, "render_one_clip", fake_render)
    assert api.rerender_clip("a.mp4", 1, 30, "t") == {"ok": True}
    assert started.wait(2)
    assert api.rerender_cancel() is True
    assert wait_for(lambda: api._rr["status"] == "cancelled")
    assert api.rerender_cancel() is False                                  # nothing left to cancel
    assert api.rerender_clip("a.mp4", 1, 30, "t") == {"ok": True}          # a new one may start
    api.rerender_cancel()


def test_cancelled_rerender_removes_part_file_and_keeps_the_old_clip(env):
    entry = _make_clip(env)
    review.save_job_cache(env.video, WORDS, AI, "s", "done")

    def dies(video, out_path, *a, **k):
        open(out_path, "wb").write(b"half")
        raise Cancelled()
    env.format.side_effect = dies
    with pytest.raises(Cancelled):
        main.rerender_clip(entry, env.out, 12.0, 30.0, "T", cancel=threading.Event())
    assert not os.path.exists(os.path.join(env.out, "Старый.mp4.part"))
    assert open(os.path.join(env.out, "Старый.mp4"), "rb").read() == b"old"


def test_cancel_while_waiting_for_the_heavy_lock_raises(env):
    entry = _make_clip(env)
    review.save_job_cache(env.video, WORDS, AI, "s", "done")
    cancel = threading.Event()
    with main.HEAVY_LOCK:
        t, box = run_in_thread(main.rerender_clip, entry, env.out, 12.0, 30.0, "T", cancel=cancel)
        cancel.set()
        t.join(5)
    assert isinstance(box.get("error"), Cancelled)


def test_update_now_is_refused_while_a_rerender_runs(api, monkeypatch):
    import app
    api._rr = {"status": "running"}
    popen = mock.Mock()
    monkeypatch.setattr(app.subprocess, "Popen", popen)
    assert "error" in api.update_now()
    popen.assert_not_called()
