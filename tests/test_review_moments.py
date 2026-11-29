"""Review of moments before montage, transcript cache, one-clip re-render, title edits, local video server.

No real media is touched: Whisper, the AI model and ffmpeg are replaced by mocks.
Run: python -m pytest tests/test_review_moments.py
"""
import json
import os
import sys
import threading
import time
import urllib.request
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import main  # noqa: E402
import media_server  # noqa: E402
import review  # noqa: E402

WORDS = [{"word": " " + w, "start": 10 + i * 0.5, "end": 10.4 + i * 0.5, "probability": 1.0}
         for i, w in enumerate("раз два три четыре пять шесть семь восемь девять десять".split())]
AI = [{"title": "Первый", "overlay": "Первый", "start": 10.0, "end": 40.0, "explanation": "почему", "category": "fight", "score": 4},
      {"title": "Второй", "overlay": "Второй", "start": 50.0, "end": 80.0, "explanation": "ещё", "category": "funny", "score": 3}]


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A fake episode, isolated _tmp and output folders, and mocks for everything heavy."""
    tmp = tmp_path / "_tmp"
    monkeypatch.setattr(review, "TMP_DIR", str(tmp))
    monkeypatch.setattr(main, "APP_DIR", str(tmp_path))
    video = tmp_path / "Show - 05.mkv"
    video.write_bytes(b"x" * 100)
    out = tmp_path / "out"

    def fake_format(video_path, out_path, subclips, **kw):
        with open(out_path, "wb") as f:
            f.write(b"rendered")
        if kw.get("on_progress"):
            kw["on_progress"](1.0)

    e = mock.Mock()
    e.video, e.out = str(video), str(out)
    e.transcribe = mock.Mock(return_value=("text", [dict(w) for w in WORDS]))
    e.find = mock.Mock(return_value=[dict(h) for h in AI])
    e.format = mock.Mock(side_effect=fake_format)
    e.ass = mock.Mock()
    monkeypatch.setattr(main, "transcribe_video", e.transcribe)
    monkeypatch.setattr(main, "find_highlights", e.find)
    monkeypatch.setattr(main, "format_video", e.format)
    monkeypatch.setattr(main, "generate_ass_subtitles", e.ass)
    monkeypatch.setattr(main, "clean_words", lambda w: w)
    return e


def run_in_thread(fn, *a, **kw):
    box = {}

    def target():
        try:
            box["result"] = fn(*a, **kw)
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc
    t = threading.Thread(target=target, daemon=True)
    t.start()
    return t, box


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def process(env, **kw):
    opts = {"review_moments": True}
    opts.update(kw.pop("options", {}))
    return main.process_video(env.video, env.out, options=opts, **kw)


# ------------------------------------------------------------------ transcript cache
def test_transcript_key_depends_on_path_size_mtime(tmp_path):
    a = tmp_path / "a.mkv"
    a.write_bytes(b"1234")
    k1 = review.source_key(str(a))
    assert k1 == review.source_key(str(a))                 # stable
    os.utime(a, (1_000_000_000, 1_000_000_000))
    k_mtime = review.source_key(str(a))
    assert k_mtime != k1                                   # mtime changed
    a.write_bytes(b"12345")
    os.utime(a, (1_000_000_000, 1_000_000_000))
    assert review.source_key(str(a)) != k_mtime            # size changed
    b = tmp_path / "b.mkv"
    b.write_bytes(b"12345")
    os.utime(b, (1_000_000_000, 1_000_000_000))
    assert review.source_key(str(b)) != review.source_key(str(a))   # path differs


def test_transcript_cache_hit_and_miss(env):
    assert review.load_transcript(env.video, "large-v3") is None       # miss: nothing saved
    review.save_transcript(env.video, WORDS, "large-v3")
    assert review.load_transcript(env.video, "large-v3") == WORDS      # hit
    assert review.load_transcript(env.video, "small") is None          # another Whisper model is another key
    os.utime(env.video, (1_000_000_000, 1_000_000_000))                # the file changed
    assert review.load_transcript(env.video, "large-v3") is None       # miss again


def test_whisper_runs_once_for_the_same_file(env):
    main.process_video(env.video, env.out, options={"review_moments": False})
    assert env.transcribe.call_count == 1
    main.process_video(env.video, env.out, options={"review_moments": False})
    assert env.transcribe.call_count == 1                  # second analysis used the cache
    assert env.find.call_count == 2                        # ...but the AI search itself ran again


# ------------------------------------------------------------------ review state transitions
def test_job_goes_running_review_running_and_renders_edited_moments(env):
    job = {"id": "j1", "status": "running", "duration": 3000.0}
    gates = {}
    t, box = run_in_thread(process, env, on_review=review.make_review_handler(job, gates))
    assert wait_for(lambda: job["status"] == "review")
    gate = gates["j1"]
    rows = job["review"]["moments"]
    assert [r["title"] for r in rows] == ["Первый", "Второй"]
    assert rows[0]["text"].startswith("раз два")           # transcript of the range, from the words
    assert env.format.call_count == 0                      # nothing rendered while waiting

    edits = [{"id": 0, "include": True, "title": "Мой заголовок", "start": "0:12.5", "end": 38},
             {"id": 1, "include": False, "title": "Второй", "start": 50, "end": 80},
             {"id": None, "include": True, "title": "Ручной", "start": 100, "end": 130.5}]
    gate.submit(edits)
    t.join(5)
    assert "error" not in box, box
    assert job["status"] == "running" and not job["review"] and "j1" not in gates
    assert len(box["result"]) == 2

    bounds = [call.args[2] for call in env.format.call_args_list]
    assert bounds == [[(12.5, 38.0)], [(100.0, 130.5)]]    # edited bounds reached ffmpeg
    titles = [call.kwargs["title"] for call in env.ass.call_args_list]
    assert titles == ["Мой заголовок", "Ручной"]           # edited title is the on-screen title
    index = main.read_clips_index(env.out)
    assert [c["title"] for c in index] == ["Мой заголовок", "Ручной"]
    assert (index[0]["start"], index[0]["end"]) == (12.5, 38.0)
    assert index[0]["why"] == "почему" and index[0]["score"] == 4     # AI data is kept for edited rows
    assert index[1]["category"] == "manual"


def test_invalid_edit_keeps_waiting_then_skip_renders_nothing(env):
    job = {"id": "j2", "status": "running", "duration": 3000.0}
    gates = {}
    t, box = run_in_thread(process, env, on_review=review.make_review_handler(job, gates))
    assert wait_for(lambda: job["status"] == "review")
    gate = gates["j2"]
    with pytest.raises(ValueError):
        gate.submit([{"id": 0, "include": True, "title": "x", "start": 30, "end": 20}])   # end before start
    with pytest.raises(ValueError):
        gate.submit([{"id": 0, "include": False, "title": "x", "start": 10, "end": 40}])  # nothing selected
    assert job["status"] == "review" and t.is_alive()      # still waiting
    gate.skip()
    t.join(5)
    assert box["result"] == [] and job.get("skipped") is True and job["status"] == "running"
    assert env.format.call_count == 0
    assert review.load_job_cache(env.video)["status"] == "review"   # a skipped episode keeps its analysis


def test_no_review_when_setting_is_off(env):
    job = {"id": "j3", "status": "running"}
    out = process(env, options={"review_moments": False}, on_review=review.make_review_handler(job, {}))
    assert len(out) == 2 and job["status"] == "running" and env.format.call_count == 2


def test_cancel_while_in_review(env):
    from video_editor import Cancelled
    cancel = threading.Event()
    job = {"id": "j4", "status": "running"}
    t, box = run_in_thread(process, env, on_review=review.make_review_handler(job, {}, cancel), cancel=cancel)
    assert wait_for(lambda: job["status"] == "review")
    cancel.set()
    t.join(5)
    assert isinstance(box.get("error"), Cancelled)


def test_closed_app_keeps_analysis_and_reuses_it(env):
    from video_editor import Cancelled
    cancel = threading.Event()
    job = {"id": "j5", "status": "running"}
    t, box = run_in_thread(process, env, on_review=review.make_review_handler(job, {}, cancel), cancel=cancel)
    assert wait_for(lambda: job["status"] == "review")
    cancel.set()                                            # the app is closed during the review
    t.join(5)
    cached = review.load_job_cache(env.video)
    assert cached["status"] == "review" and len(cached["highlights"]) == 2 and cached["words_data"]

    job2 = {"id": "j6", "status": "running"}
    gates = {}
    t2, box2 = run_in_thread(process, env, on_review=review.make_review_handler(job2, gates))
    assert wait_for(lambda: job2["status"] == "review")
    gates["j6"].skip()
    t2.join(5)
    assert env.transcribe.call_count == 1 and env.find.call_count == 1   # no Whisper, no AI the second time


def test_changed_options_invalidate_cached_highlights(env):
    job = {"id": "j7", "status": "running"}
    gates = {}
    t, _ = run_in_thread(process, env, on_review=review.make_review_handler(job, gates))
    assert wait_for(lambda: job["status"] == "review")
    gates["j7"].submit([{"id": 0, "include": True, "title": "A", "start": 10, "end": 40}])
    t.join(5)
    # the finished episode is marked done; with other options the analysis is redone anyway
    job2 = {"id": "j8", "status": "running"}
    gates2 = {}
    t2, _ = run_in_thread(process, env, options={"max_clips": 2}, on_review=review.make_review_handler(job2, gates2))
    assert wait_for(lambda: job2["status"] == "review")
    gates2["j8"].skip()
    t2.join(5)
    assert env.find.call_count == 2


# ------------------------------------------------------------------ pure helpers
def test_parse_ts_and_text_for_range():
    assert review.parse_ts("1:23.5") == 83.5 and review.parse_ts("0:01:23,5") == 83.5 and review.parse_ts(7) == 7.0
    with pytest.raises(ValueError):
        review.parse_ts("abc")
    assert review.text_for_range(WORDS, 10.0, 11.4) == "раз два три"


def test_apply_edits_clamps_to_duration():
    out = review.apply_edits(AI, [{"id": 0, "include": True, "title": "", "start": 10, "end": 5000}], duration=100)
    assert out[0]["end"] == 100 and out[0]["title"] == "Первый"


# ------------------------------------------------------------------ re-render one clip
def _make_clip(env, title="Старый", start=10.0, end=40.0):
    os.makedirs(env.out, exist_ok=True)
    with open(os.path.join(env.out, "Старый.mp4"), "wb") as f:
        f.write(b"old")
    entry = {"file": "Старый.mp4", "title": title, "why": "почему", "category": "fight", "score": 4, "duration": 30.0,
             "source": os.path.basename(env.video), "source_path": env.video, "show": "Show", "episode": "05",
             "start": start, "end": end, "created": 123.0}
    other = {"file": "Другой.mp4", "title": "Другой", "created": 5.0}
    main.write_clips_index(env.out, [other, entry])
    return entry


def test_rerender_replaces_file_and_entry_using_cached_transcript(env):
    entry = _make_clip(env)
    review.save_job_cache(env.video, [dict(w) for w in WORDS], AI, "sig", "done")
    new = main.rerender_clip(entry, env.out, 12.0, 30.0, "Новое имя")
    assert env.transcribe.call_count == 0                  # cached words, Whisper not needed
    assert open(os.path.join(env.out, "Старый.mp4"), "rb").read() == b"rendered"
    assert not os.path.exists(os.path.join(env.out, "Старый.mp4.part"))
    assert env.format.call_args.args[2] == [(12.0, 30.0)]
    assert env.ass.call_args.kwargs["title"] == "Новое имя"
    index = main.read_clips_index(env.out)
    assert [c["file"] for c in index] == ["Другой.mp4", "Старый.mp4"]       # replaced in place, no duplicate
    got = index[1]
    assert (got["title"], got["start"], got["end"]) == ("Новое имя", 12.0, 30.0)
    assert got["created"] == 123.0 and got["why"] == "почему" and got["source"] == entry["source"]
    assert new["file"] == "Старый.mp4" and got["duration"] == 18.0


def test_rerender_without_cached_transcript_retranscribes_with_notice(env):
    entry = _make_clip(env)
    notes = []
    main.rerender_clip(entry, env.out, 12.0, 30.0, "T", notice=notes.append)
    assert env.transcribe.call_count == 1
    assert notes and "заново" in notes[0]
    assert review.load_transcript(env.video, "large-v3") is not None   # and now it is cached


def test_rerender_finds_source_through_job_cache_and_reports_missing(env):
    entry = _make_clip(env)
    review.save_job_cache(env.video, WORDS, AI, "s", "done")
    old = dict(entry)
    old.pop("source_path")                                  # a clip made before source_path existed
    main.rerender_clip(old, env.out, 12.0, 30.0, "T")
    assert env.format.call_count == 1
    gone = dict(old, source="Нет такого.mkv")
    with pytest.raises(FileNotFoundError, match="Не нашёл исходную серию"):
        main.rerender_clip(gone, env.out, 12.0, 30.0, "T")


def test_failed_rerender_keeps_old_file_and_entry(env):
    entry = _make_clip(env)
    review.save_job_cache(env.video, WORDS, AI, "s", "done")
    env.format.side_effect = RuntimeError("ffmpeg died")
    with pytest.raises(RuntimeError):
        main.rerender_clip(entry, env.out, 12.0, 30.0, "T")
    assert open(os.path.join(env.out, "Старый.mp4"), "rb").read() == b"old"
    assert main.read_clips_index(env.out)[1]["title"] == "Старый"


# ------------------------------------------------------------------ Api (title edit, review wiring)
@pytest.fixture
def api(tmp_path):
    """The Api object without its constructor (that starts GPU/Ollama pollers) and without app.py's import side effects."""
    saved = (sys.stdout, sys.stderr, os.getcwd())
    try:
        import app
    finally:
        sys.stdout, sys.stderr = saved[0], saved[1]
        os.chdir(saved[2])
    a = app.Api.__new__(app.Api)
    a._settings = {"out_dir": str(tmp_path / "clips"), "remove_silence": True, "style": {}}
    a._jobs = mock.Mock(running=False, gates={})
    a._rr = {"status": "idle"}
    a._rr_cancel = threading.Event()
    a._rr_lock = threading.Lock()
    os.makedirs(a._settings["out_dir"])
    return a


def test_title_edit_is_saved_to_clips_json(api):
    out = api._settings["out_dir"]
    open(os.path.join(out, "a.mp4"), "wb").write(b"v")
    main.write_clips_index(out, [{"file": "a.mp4", "title": "Старое", "score": 3}])
    assert api.set_clip_title("a.mp4", "  Новое название  ") == {"title": "Новое название"}
    assert main.read_clips_index(out)[0]["title"] == "Новое название"
    assert main.read_clips_index(out)[0]["score"] == 3                  # other fields untouched
    assert "error" in api.set_clip_title("a.mp4", "   ")                # empty title is refused
    assert "error" in api.set_clip_title("missing.mp4", "x")
    # the upload queue builds titles from clips.json, so the edit reaches the templates
    import app
    entry = main.read_clips_index(out)[0]
    assert app.Uploads.render("{название}!", entry) == "Новое название!"


def test_title_edit_of_clip_without_entry_creates_one(api):
    out = api._settings["out_dir"]
    open(os.path.join(out, "old.mp4"), "wb").write(b"v")
    with mock.patch("app.probe_duration", return_value=12.0):
        api.set_clip_title("old.mp4", "Имя")
    e = main.read_clips_index(out)[0]
    assert e["file"] == "old.mp4" and e["title"] == "Имя" and e["duration"] == 12.0


def test_api_review_submit_and_skip_use_the_gate(api):
    gate = review.ReviewGate(AI, WORDS, 3000.0)
    api._jobs.gates = {"j": gate}
    assert "error" in api.review_submit("j", [{"id": 0, "include": True, "title": "x", "start": 30, "end": 20}])
    assert api.review_submit("j", [{"id": 0, "include": True, "title": "x", "start": 10, "end": 20}]) == {"ok": True}
    assert gate.action == "go" and gate.result[0]["end"] == 20.0
    assert "error" in api.review_submit("nope", [])
    g2 = review.ReviewGate(AI, WORDS)
    api._jobs.gates = {"k": g2}
    assert api.review_skip("k") is True and g2.action == "skip"
    api._jobs.gates = {"t": review.ReviewGate(AI, WORDS)}
    assert api.review_text("t", "0:10", "0:11.4") == "раз два три"


def test_api_rerender_refused_while_jobs_run_or_for_legacy_clip(api):
    assert "error" in api.rerender_clip("a.mp4", 1, 20, "t")            # no clips.json entry
    main.write_clips_index(api._settings["out_dir"], [{"file": "a.mp4", "title": "t"}])
    assert "error" in api.rerender_clip("a.mp4", 20, 1, "t")            # end before start
    assert "error" in api.rerender_clip("a.mp4", "abc", 1, "t")


# ------------------------------------------------------------------ local video server
def test_media_server_serves_range_and_blocks_foreign_paths(tmp_path):
    (tmp_path / "c.mp4").write_bytes(bytes(range(256)) * 4)
    (tmp_path / "secret.txt").write_text("no")
    srv = media_server.MediaServer(lambda: str(tmp_path))
    try:
        url = srv.url_for("c.mp4")
        assert url.startswith("http://127.0.0.1:") and "?v=" in url
        with urllib.request.urlopen(url) as r:
            assert r.status == 200 and len(r.read()) == 1024 and r.headers["Accept-Ranges"] == "bytes"
        req = urllib.request.Request(url, headers={"Range": "bytes=10-19"})
        with urllib.request.urlopen(req) as r:
            assert r.status == 206 and r.read() == bytes(range(10, 20)) and r.headers["Content-Range"] == "bytes 10-19/1024"
        base = url.rsplit("/", 2)[0]
        for bad in (f"{base}/wrongtoken/c.mp4", f"{base}/{srv.token}/secret.txt", f"{base}/{srv.token}/..%2Fsecret.txt",
                    f"{base}/{srv.token}/nope.mp4"):
            with pytest.raises(urllib.error.HTTPError) as ei:
                urllib.request.urlopen(bad)
            assert ei.value.code == 404
    finally:
        srv.stop()


# ------------------------------------------------------------------ one heavy stage at a time, several episodes in flight
def test_heavy_stages_never_overlap_between_threads(env, tmp_path):
    video2 = tmp_path / "Show - 06.mkv"
    video2.write_bytes(b"y" * 50)
    state = {"now": 0, "max": 0}
    lock = threading.Lock()

    def slow(*a, **kw):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1

    real_format = env.format.side_effect

    def fmt(*a, **kw):
        slow()
        return real_format(*a, **kw)

    def tr(*a, **kw):
        slow()
        return ("t", [dict(w) for w in WORDS])

    def fnd(*a, **kw):
        slow()
        return [dict(h) for h in AI]
    env.format.side_effect, env.transcribe.side_effect, env.find.side_effect = fmt, tr, fnd
    ts = [run_in_thread(main.process_video, v, env.out, options={"review_moments": False}) for v in (env.video, str(video2))]
    for t, box in ts:
        t.join(10)
        assert "error" not in box, box
    assert state["max"] == 1


def _load_app():
    saved = (sys.stdout, sys.stderr, os.getcwd())
    try:
        import app
    finally:
        sys.stdout, sys.stderr = saved[0], saved[1]
        os.chdir(saved[2])
    return app


def test_review_does_not_block_the_queue(env, tmp_path, monkeypatch):
    app = _load_app()
    v2 = tmp_path / "Show - 06.mkv"
    v2.write_bytes(b"z" * 20)
    monkeypatch.setattr(app, "probe_duration", lambda p: 1400.0)
    monkeypatch.setattr(app, "grab_frame", lambda *a, **k: None)
    seen = []

    def fake_process(path, out, **kw):
        seen.append(os.path.basename(path))
        kw["on_review"]([dict(h) for h in AI], [])       # the real handler: running -> review -> running
        return []
    monkeypatch.setattr(app, "process_video", fake_process)
    settings = {"music": "", "remove_silence": True, "ollama_model": "m", "style": {}, "out_dir": env.out}
    jobs = app.Jobs(mock.Mock(_settings=settings))
    assert jobs.add([env.video, str(v2)]) == 2
    j1, j2 = jobs.items
    assert jobs.start()
    assert wait_for(lambda: j1["status"] == "review" and j2["status"] == "review")   # 2nd episode analysed while 1st waits
    assert seen == ["Show - 05.mkv", "Show - 06.mkv"] and set(jobs.gates) == {j1["id"], j2["id"]}
    jobs.gates[j1["id"]].submit([{"id": 0, "include": True, "title": "A", "start": 10, "end": 40}])
    assert wait_for(lambda: j1["status"] in ("done", "empty"))
    assert j2["status"] == "review" and jobs.running           # the other one still waits for its owner
    jobs.gates[j2["id"]].skip()
    assert wait_for(lambda: j2["status"] == "skipped" and not jobs.running)


# ------------------------------------------------------------------ busy files on Windows
def test_rerender_retries_a_busy_file(env, monkeypatch):
    entry = _make_clip(env)
    review.save_job_cache(env.video, WORDS, AI, "s", "done")
    monkeypatch.setattr(main, "REPLACE_PAUSE", 0)
    real, fails = os.replace, {"n": 2}

    def flaky(src, dst):
        if fails["n"] > 0:
            fails["n"] -= 1
            raise PermissionError(32, "in use")
        return real(src, dst)
    monkeypatch.setattr(main.os, "replace", flaky)
    new = main.rerender_clip(entry, env.out, 12.0, 30.0, "T")
    assert new["file"] == "Старый.mp4" and "note" not in new
    assert open(os.path.join(env.out, "Старый.mp4"), "rb").read() == b"rendered"


def test_rerender_keeps_old_file_and_saves_new_next_to_it_when_stuck(env, monkeypatch):
    entry = _make_clip(env)
    review.save_job_cache(env.video, WORDS, AI, "s", "done")
    monkeypatch.setattr(main, "REPLACE_PAUSE", 0)
    real = os.replace

    def busy(src, dst):
        if os.path.basename(dst) == "Старый.mp4":
            raise PermissionError(32, "in use")
        return real(src, dst)
    monkeypatch.setattr(main.os, "replace", busy)
    notes = []
    new = main.rerender_clip(entry, env.out, 12.0, 30.0, "Новое", notice=notes.append)
    assert new["file"] == "Старый_новый.mp4" and "Старый_новый.mp4" in new["note"] and notes
    assert open(os.path.join(env.out, "Старый.mp4"), "rb").read() == b"old"              # untouched
    assert open(os.path.join(env.out, "Старый_новый.mp4"), "rb").read() == b"rendered"
    assert not os.path.exists(os.path.join(env.out, "Старый.mp4.part"))
    files = [c["file"] for c in main.read_clips_index(env.out)]
    assert files == ["Другой.mp4", "Старый_новый.mp4"]                                    # entry points at the new file
    # a second stuck re-render overwrites the «_новый» file instead of adding a twin entry
    entry2 = main.read_clips_index(env.out)[1]
    entry2["file"] = "Старый.mp4"
    main.rerender_clip(entry2, env.out, 13.0, 30.0, "Ещё")
    assert [c["file"] for c in main.read_clips_index(env.out)].count("Старый_новый.mp4") == 1


def test_media_server_does_not_keep_the_file_open(tmp_path):
    f = tmp_path / "c.mp4"
    f.write_bytes(b"a" * 1000)
    srv = media_server.MediaServer(lambda: str(tmp_path))
    try:
        with urllib.request.urlopen(srv.url_for("c.mp4")) as r:
            r.read()
        (tmp_path / "n.tmp").write_bytes(b"b")
        os.replace(tmp_path / "n.tmp", f)               # fails on Windows if the server still holds the handle
        assert f.read_bytes() == b"b"
    finally:
        srv.stop()


def test_cleanup_frames_removes_only_old_files(env):
    d = os.path.join(review.TMP_DIR, "frames")
    os.makedirs(d)
    old, new = os.path.join(d, "old.jpg"), os.path.join(d, "new.jpg")
    for p in (old, new):
        open(p, "wb").write(b"x")
    ago = time.time() - 8 * 86400
    os.utime(old, (ago, ago))
    assert review.cleanup_frames(7) == 1
    assert not os.path.exists(old) and os.path.exists(new)
