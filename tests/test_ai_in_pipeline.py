"""The Qwen moment picker inside the review / cache / HEAVY_LOCK pipeline of main.process_video.

Nothing heavy runs: Whisper, the AI call and ffmpeg are the mocks of test_review_moments.env.
"""
import pytest

import main
import review
from analyzer import AnalysisError
from test_review_moments import env  # noqa: F401  (fixture)

MANUAL = [{"start": 100.0, "end": 130.0, "title": "Свой момент"}]


def test_ai_call_gets_context_and_status_and_runs_under_the_heavy_lock(env):  # noqa: F811
    seen, events = {}, []

    def find(words, **kw):
        seen.update(kw)
        seen["locked"] = not main.HEAVY_LOCK.acquire(blocking=False)
        kw["on_status"]("часть 1 из 2 · осталось около 3 мин")
        kw["on_progress"](0.5)
        return [{"title": "Первый", "start": 10.0, "end": 40.0, "explanation": "почему", "category": "hype", "score": 4}]

    env.find.side_effect = find
    main.process_video(env.video, env.out, ai_model="qwen-uncensored", options={"review_moments": False, "num_ctx": 16384},
                       on_event=lambda kind, data: events.append((kind, data)))
    assert seen["model_name"] == "qwen-uncensored" and seen["num_ctx"] == 16384 and seen["locked"]
    assert main.HEAVY_LOCK.acquire(blocking=False), "the lock is free again after the analysis"
    main.HEAVY_LOCK.release()
    notes = [d.get("note") for k, d in events if k == "step" and d["step"] == 1]
    assert "часть 1 из 2 · осталось около 3 мин" in notes and notes[-1] == ""


def test_failed_ai_is_an_error_and_is_not_cached(env):  # noqa: F811
    env.find.side_effect = AnalysisError("Ollama не запущена: не могу подключиться")
    with pytest.raises(AnalysisError):
        main.process_video(env.video, env.out, options={"review_moments": False})
    assert review.load_job_cache(env.video) is None, "a failed analysis leaves no cached moments"
    assert main.HEAVY_LOCK.acquire(blocking=False), "the lock is released when the AI fails"
    main.HEAVY_LOCK.release()
    assert review.load_transcript(env.video, "large-v3"), "the transcript stays cached: Whisper is not run again"
    # Ollama is started: the next run asks the AI again and works
    env.find.side_effect = None
    assert len(main.process_video(env.video, env.out, options={"review_moments": False})) == 2
    assert env.find.call_count == 2 and env.transcribe.call_count == 1


def test_failed_ai_with_typed_timecodes_cuts_them_and_asks_the_ai_next_time(env):  # noqa: F811
    job, gates = {"id": "a1", "status": "running"}, {}
    env.find.side_effect = AnalysisError("Ollama не хватило памяти")
    opts = {"review_moments": False, "moments": MANUAL, "moments_plus_ai": True}
    files = main.process_video(env.video, env.out, options=opts)
    assert len(files) == 1, "only the typed moment is cut"

    # the same episode again, now paused on the review screen (so the cache is in the «review» state)
    opts["review_moments"] = True
    from test_review_moments import run_in_thread, wait_for
    t, _ = run_in_thread(main.process_video, env.video, env.out, options=opts,
                         on_review=review.make_review_handler(job, gates))
    assert wait_for(lambda: job["status"] == "review")
    cached = review.load_job_cache(env.video)
    assert cached["signature"].endswith(":ai-failed") and len(cached["highlights"]) == 1
    gates["a1"].skip()
    t.join(5)

    # the AI works now: the saved (manual-only) moments are not reused, the AI is asked again
    env.find.side_effect = None
    job2, gates2 = {"id": "a2", "status": "running"}, {}
    t2, _ = run_in_thread(main.process_video, env.video, env.out, options=opts,
                          on_review=review.make_review_handler(job2, gates2))
    assert wait_for(lambda: job2["status"] == "review")
    assert env.find.call_count == 3
    assert len(review.load_job_cache(env.video)["highlights"]) == 3, "the typed moment + two AI moments"
    gates2["a2"].skip()
    t2.join(5)


def test_cached_analysis_depends_on_model_and_context():
    base = dict(main.DEFAULT_OPTIONS)
    sig = review.options_signature(base, "qwen-uncensored")
    assert sig == review.options_signature(dict(base), "qwen-uncensored")
    assert sig != review.options_signature(base, "llama3.1")
    assert sig != review.options_signature({**base, "num_ctx": 8192}, "qwen-uncensored")
