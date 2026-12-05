"""Moment picker tests. Ollama is always a fake (see conftest.py); no model, Whisper or FFmpeg is run."""
import contextlib
import json

import httpx
import pytest

import analyzer
from analyzer import AnalysisError, BadAnswer
from conftest import answer, moment, prompt_line_ids, response


def span(blk):
    return blk[-1]["end"] - blk[0]["start"]


# ------------------------------------------------------------------ block sizing

def test_blocks_grow_with_context(lines):
    plans = {ctx: analyzer.plan_blocks(lines, ctx) for ctx in analyzer.NUM_CTX_CHOICES}
    n8, n16, n32 = (len(plans[c]) for c in (8192, 16384, 32768))
    # synthetic 24-minute episode: blocks are capped at 8 minutes whatever the context is, only 8k is shorter
    assert n8 >= n16 == n32 and 3 <= n16 <= 5
    assert span(plans[8192][0]) <= span(plans[16384][0]) == span(plans[32768][0])
    assert 300 <= span(plans[8192][0]) <= analyzer.MAX_BLOCK_SEC and 420 <= span(plans[16384][0]) <= analyzer.MAX_BLOCK_SEC + 30
    # a block never fills more than ~70% of the context (estimated tokens of the whole request)
    for ctx in (8192, 16384):
        blk = plans[ctx][0]
        quota = analyzer._block_quota(span(blk))
        prompt = analyzer._block_prompt(blk, analyzer.DEFAULT_CATEGORIES, 25, 60, quota)
        assert (analyzer._est_tokens(prompt) + analyzer._block_predict(quota)) / ctx <= 0.70


@pytest.mark.parametrize("ctx", analyzer.NUM_CTX_CHOICES)
def test_every_block_fits_the_context_and_overlaps(lines, ctx):
    blocks = analyzer.plan_blocks(lines, ctx)
    covered = set()
    for blk in blocks:
        quota = analyzer._block_quota(span(blk))
        prompt = analyzer._block_prompt(blk, analyzer.DEFAULT_CATEGORIES, 25, 60, quota)
        assert analyzer._est_tokens(prompt) + analyzer._block_predict(quota) <= ctx
        covered.update(ln["i"] for ln in blk)
    assert covered == {ln["i"] for ln in lines}, "no line of the episode is lost"
    for a, b in zip(blocks, blocks[1:]):
        overlap = a[-1]["end"] - b[0]["start"]
        assert overlap >= analyzer.BLOCK_OVERLAP_MIN - 10, "neighbours overlap, so a moment on a border is whole"
        assert b[0]["start"] > a[0]["start"]


def test_rank_prompt_fits_small_context(lines):
    cands = [{"l0": i, "l1": i + 14, "key": i + 10, "start": lines[i]["start"], "end": lines[i + 14]["end"],
              "category": "hype"} for i in range(0, 14 * 30, 30)]
    prompt = analyzer._rank_prompt(cands, lines, 8192)
    assert analyzer._est_tokens(prompt) + analyzer._rank_predict(len(cands)) <= 8192
    assert "➤" in prompt and "#13 " in prompt


# ------------------------------------------------------------------ request body

def test_request_body(fake):
    o = fake()
    o.queue.append(answer({"moments": []}))
    schema = analyzer._block_schema(["hype", "funny"])
    assert analyzer._ask("qwen-uncensored", "привет", schema, num_predict=480, num_ctx=16384) == {"moments": []}
    body = o.posts[0]
    assert body["model"] == "qwen-uncensored"
    assert body["think"] is False
    assert body["stream"] is True
    assert body["keep_alive"] == "30m"
    assert body["format"] == schema
    opt = body["options"]
    assert opt["num_ctx"] == 16384
    assert opt["num_predict"] == 480
    assert 2 <= opt["num_thread"] <= 8
    assert opt["temperature"] <= 0.3
    assert "num_gpu" not in opt, "Ollama decides how many layers go to the video card"
    t = body["_timeout"]
    assert t.connect <= 10 and t.read >= 1800


def test_schema_is_short_and_never_asks_for_transcript_text():
    item = analyzer._block_schema(["hype"])["properties"]["moments"]["items"]
    assert list(item["properties"]) == ["key_line", "first_line", "last_line", "category", "why", "score", "title"]
    assert item["properties"]["category"]["enum"] == ["hype"]
    assert analyzer._RANK_SCHEMA["properties"]["ranking"]["items"] == {"type": "integer"}
    prompt = analyzer._block_prompt([], ["hype"], 25, 60, 4)
    assert "не цитируй" in prompt and "60 символов" in prompt and "до 4 лучших" in prompt


def test_num_predict_is_bounded_by_the_schema(fake, words):
    o = fake(moments=lambda ids, n: [moment(ids, 0.5)])
    analyzer.find_highlights(words, num_ctx=8192)
    for b in o.blocks:
        assert 200 <= b["options"]["num_predict"] <= analyzer._block_predict(analyzer.MAX_MOMENTS_PER_BLOCK) <= 1700
    rank = [b for b in o.generate if "ranking" in b["format"]["properties"]]
    assert rank and all(b["options"]["num_predict"] <= 200 for b in rank)


def test_old_ollama_without_think_or_schema(fake):
    o = fake()
    o.queue += [response(400, {"error": '"llama3.1" does not support thinking'}),
                response(400, {"error": "invalid format"}),
                answer({"moments": []})]
    assert analyzer._ask("llama3.1", "x", analyzer._block_schema(["hype"])) == {"moments": []}
    assert "think" not in o.posts[1] and o.posts[2]["format"] == "json"


# ------------------------------------------------------------------ JSON retry

def test_json_retry_once(fake):
    o = fake()
    o.queue += [answer("Вот лучшие моменты серии:"), answer('```json\n{"moments": []}\n```')]
    assert analyzer._ask("qwen-uncensored", "x", analyzer._block_schema(["hype"])) == {"moments": []}
    assert len(o.posts) == 2


def test_json_broken_twice_is_an_error(fake):
    o = fake()
    o.queue += [answer("не json"), answer("{опять не json")]
    with pytest.raises(BadAnswer) as e:
        analyzer._ask("qwen-uncensored", "x", analyzer._block_schema(["hype"]))
    assert "qwen-uncensored" in str(e.value) and "JSON" in str(e.value)
    assert len(o.posts) == 2


def test_cut_off_answer_is_retried_with_more_room(fake):
    o = fake()
    o.queue += [answer('{"moments": [{"key_line": 5, "first', done_reason="length"), answer({"moments": []})]
    analyzer._ask("qwen-uncensored", "x", analyzer._block_schema(["hype"]), num_predict=300)
    assert [b["options"]["num_predict"] for b in o.posts] == [300, 600]


# ------------------------------------------------------------------ errors

def test_ollama_not_running(monkeypatch, words):
    def refused(*a, **k):
        raise httpx.ConnectError("[WinError 10061] connection refused")

    monkeypatch.setattr(analyzer.httpx, "get", refused)
    with pytest.raises(AnalysisError) as e:
        analyzer.find_highlights(words)
    assert "Ollama не запущена" in str(e.value)

    monkeypatch.setattr(analyzer.httpx, "post", refused)
    with pytest.raises(AnalysisError) as e:
        analyzer._ask("qwen-uncensored", "x", analyzer._RANK_SCHEMA)
    assert "Ollama не запущена" in str(e.value)


def test_missing_model_falls_back_to_the_best_installed(fake, words, capsys):
    o = fake(models=["mistral:latest", "llama3.1:latest", "qwen2.5:14b", "nomic-embed-text:latest"],
             moments=lambda ids, n: [moment(ids, 0.5)])
    assert analyzer.find_highlights(words, model_name="qwen-uncensored")
    assert {b["model"] for b in o.posts} == {"qwen2.5:14b"}, "generate calls and the unload use the fallback"
    assert "Модель qwen-uncensored не найдена в Ollama, использую qwen2.5:14b" in capsys.readouterr().out


def test_model_preference_order():
    pick = analyzer.best_installed_model
    everything = ["mistral:latest", "llama3.1:latest", "qwen3:8b", "qwen2.5:14b", "qwen3.5:27b",
                  "qwen-uncensored:latest"]
    assert pick(everything) == "qwen-uncensored"
    assert pick(everything[:-1]) == "qwen3.5:27b"
    assert pick(everything[:-2]) == "qwen2.5:14b"
    assert pick(everything[:-3]) == "qwen3:8b"
    assert pick(["qwen3:8b", "qwen3.6:27b"]) == "qwen3.6:27b", "among other Qwens a 27B one first"
    assert pick(everything[:-4]) == "llama3.1"
    assert pick(["nomic-embed-text:latest", "mistral:latest"]) == "mistral"
    assert pick(["nomic-embed-text:latest"]) is None and pick([]) is None


def test_no_models_at_all_is_an_error_with_a_hint(fake, words):
    o = fake(models=[])
    with pytest.raises(AnalysisError) as e:
        analyzer.find_highlights(words, model_name="qwen-uncensored")
    msg = str(e.value)
    assert "нет ни одной" in msg and "ollama pull qwen3.5:27b" in msg and "qwen-uncensored" in msg
    assert not o.posts, "no generate call and no unload when there is no model"


def test_model_404_from_generate(fake):
    o = fake()
    o.queue.append(response(404, {"error": "model 'qwen-uncensored' not found"}))
    with pytest.raises(AnalysisError) as e:
        analyzer._ask("qwen-uncensored", "x", analyzer._RANK_SCHEMA)
    assert "qwen-uncensored" in str(e.value) and "не установлена" in str(e.value) and "ollama pull" in str(e.value)
    assert not isinstance(e.value, BadAnswer)


@pytest.mark.parametrize("text", [
    "model requires more system memory (20.1 GiB) than is available (9.3 GiB)",
    "llama runner process has terminated: CUDA error: out of memory",
])
def test_out_of_memory(fake, words, text):
    o = fake()
    o.queue.append(response(500, {"error": text}))
    with pytest.raises(AnalysisError) as e:
        analyzer.find_highlights(words)
    msg = str(e.value)
    assert "не хватило памяти" in msg and "контекст" in msg and text[:30] in msg
    assert len(o.unloads) == 1, "the model is unloaded after a failure too"


def test_all_blocks_broken_is_a_failure_not_an_empty_list(fake, words):
    o = fake()
    o.queue += [answer("мусор")] * 40
    with pytest.raises(AnalysisError) as e:
        analyzer.find_highlights(words)
    assert "JSON" in str(e.value)
    assert len(o.unloads) == 1


def test_ai_found_nothing_is_an_empty_list(fake, words):
    o = fake(moments=lambda ids, n: [])
    assert analyzer.find_highlights(words) == []
    assert len(o.blocks) >= 1 and len(o.unloads) == 1


def test_broken_block_and_nothing_found_is_a_failure(fake, words):
    o = fake(moments=lambda ids, n: [])
    o.queue += [answer("мусор"), answer("мусор")]  # the first block fails twice, the others find nothing
    with pytest.raises(AnalysisError) as e:
        analyzer.find_highlights(words, num_ctx=8192)
    assert "1 из" in str(e.value) and "JSON" in str(e.value)
    assert len(o.unloads) == 1


def test_one_broken_block_does_not_kill_the_analysis(fake, words, capsys):
    o = fake(moments=lambda ids, n: [moment(ids, 0.5)])
    o.queue += [answer("мусор"), answer("мусор")]  # the first block fails twice
    res = analyzer.find_highlights(words, num_ctx=8192)
    assert res
    assert "Ошибка ИИ в части 1" in capsys.readouterr().out


# ------------------------------------------------------------------ model choice

def test_resolve_and_migrate_model():
    both = ["llama3.1:latest", "qwen-uncensored:latest"]
    assert analyzer.resolve_model("qwen-uncensored", both) == "qwen-uncensored"
    assert analyzer.resolve_model("llama3.1", both) == "llama3.1", "an installed choice is respected"
    assert analyzer.resolve_model("llama3.1", ["qwen-uncensored:latest"]) == "qwen-uncensored"
    assert analyzer.resolve_model("qwen2.5:14b", ["qwen2.5:14b"]) == "qwen2.5:14b"
    assert analyzer.resolve_model("llama3.1", ["mistral:latest"]) == "mistral"
    with pytest.raises(AnalysisError):
        analyzer.resolve_model("llama3.1", [])
    # settings migration: only llama3.1 -> qwen, only when qwen is installed
    assert analyzer.migrate_default_model("llama3.1", both) == "qwen-uncensored"
    assert analyzer.migrate_default_model("llama3.1", ["llama3.1:latest"]) == "llama3.1"
    assert analyzer.migrate_default_model("mistral", both) == "mistral"


def test_defaults():
    import inspect
    sig = inspect.signature(analyzer.find_highlights)
    assert sig.parameters["model_name"].default == "qwen-uncensored"
    assert sig.parameters["num_ctx"].default == 16384 == analyzer.DEFAULT_NUM_CTX
    assert analyzer.normalize_num_ctx("32768") == 32768
    assert analyzer.normalize_num_ctx("999") == 16384 and analyzer.normalize_num_ctx(None) == 16384


# ------------------------------------------------------------------ dedupe / diversity

def cand(start, end, total, llm=8.0, category="hype", l0=None, key=None, l1=None, block=1):
    l0 = int(start) if l0 is None else l0
    l1 = int(end) if l1 is None else l1
    return {"start": float(start), "end": float(end), "total": float(total), "llm": llm, "category": category,
            "l0": l0, "l1": l1, "key": l1 - 1 if key is None else key, "audio": 0.0, "block": block, "title": f"t{start}", "why": ""}


def test_dedupe_keeps_the_higher_score():
    low = cand(100, 140, 7.0)
    high = cand(110, 150, 9.0, block=2)      # the same moment seen from the neighbour block
    other = cand(400, 440, 6.0)
    uniq = analyzer.dedupe_candidates([low, other, high])
    assert [c["start"] for c in uniq] == [110.0, 400.0]
    assert uniq[0]["total"] == 9.5, "found twice independently: a small bonus"


def test_dedupe_short_clip_inside_a_long_one_and_same_key_line():
    long, short = cand(100, 160, 8.0), cand(120, 135, 9.0)
    assert [c["start"] for c in analyzer.dedupe_candidates([long, short])] == [120.0]
    a = cand(100, 130, 8.0, l0=10, key=20, l1=21)
    b = cand(125, 160, 7.0, l0=19, key=20, l1=30, block=2)   # barely overlaps in time, but the same punchline
    assert [c["total"] for c in analyzer.dedupe_candidates([a, b])] == [8.5]
    same_block = analyzer.dedupe_candidates([cand(100, 140, 8.0), cand(110, 150, 7.0)])
    assert [c["total"] for c in same_block] == [8.0], "two answers of one block give no bonus"


def test_diversity_not_five_clips_from_one_scene():
    scene = [cand(600 + 40 * k, 630 + 40 * k, 9.5 - 0.1 * k, llm=9.0) for k in range(5)]   # one hot scene
    others = [cand(100, 130, 7.0), cand(1000, 1030, 6.8), cand(1300, 1330, 6.5)]
    chosen = analyzer.select_clips(scene + others, max_clips=5)
    in_scene = [c for c in chosen if 600 <= c["start"] < 830]
    assert len(chosen) == 5
    assert len(in_scene) <= 3 and {100.0, 1000.0, 1300.0} <= {c["start"] for c in chosen}
    assert chosen[0]["start"] == 600.0, "the best clip is still taken first"
    for a in chosen:
        assert sum(1 for b in chosen if abs((a["start"] + a["end"]) - (b["start"] + b["end"])) / 2 < 120) <= 2


def test_selection_never_overlaps_and_weak_neighbours_are_skipped():
    pool = [cand(100, 140, 9.0), cand(138, 170, 8.9), cand(150, 190, 6.5, llm=6.0)]
    chosen = analyzer.select_clips(pool, max_clips=3)
    assert [c["start"] for c in chosen] == [100.0], "an overlapping clip and a weak one from the same scene are out"


def test_selection_prefers_a_new_category_on_a_tie():
    pool = [cand(100, 130, 9.0, category="hype"), cand(400, 430, 8.0, category="hype"),
            cand(700, 730, 7.9, category="funny")]
    assert [c["category"] for c in analyzer.select_clips(pool, max_clips=2)] == ["hype", "funny"]


# ------------------------------------------------------------------ the whole analysis

def test_find_highlights_contract_progress_and_unload(fake, words, tmp_path, monkeypatch):
    monkeypatch.setattr(analyzer, "loudness_curve", lambda path: None)
    monkeypatch.setattr(analyzer, "_scene_cuts", lambda path, t0, t1: [])
    o = fake(moments=lambda ids, n: [moment(ids, 0.3, score=7, category="funny"), moment(ids, 0.7, score=9)],
             ranking=lambda n: list(reversed(range(n))))
    notes, prog = [], []
    report = tmp_path / "report.json"
    res = analyzer.find_highlights(words, categories=["hype", "funny"], max_clips=4, video_path="episode.mkv",
                                   report_path=str(report), on_progress=prog.append, on_status=notes.append,
                                   num_ctx=8192)
    assert 1 <= len(res) <= 4
    assert res == sorted(res, key=lambda h: h["start"])
    for h in res:
        assert set(h) == {"title", "start", "end", "explanation", "category", "score"}
        assert 15 <= h["end"] - h["start"] <= 70 and 1 <= h["score"] <= 5
        assert h["category"] in ("hype", "funny") and h["title"]
    for a, b in zip(res, res[1:]):
        assert a["end"] <= b["start"], "clips do not overlap"
    # progress: «часть N из M» before every model call, an ETA from the second call on
    total = len(o.blocks)
    assert total == len(analyzer.plan_blocks(analyzer._split_lines(analyzer.clean_words(words)), 8192)) == 4
    assert notes[0].startswith(f"часть 1 из {total}")
    waits = [n for n in notes if "читает текст" in n]
    assert len(waits) == total and f"часть {total} из {total}" in waits[-1] and "остал" in waits[-1]
    assert any("ИИ пишет ответ" in n for n in notes), "the status follows the streamed answer"
    assert "сравниваю" in notes[-1]
    assert prog == sorted(prog) and prog[-1] == 1.0
    # one ranking call, then exactly one unload, and it is the last request
    assert len(o.generate) == total + 1
    assert o.posts[-1] == {**o.posts[-1], "model": "qwen-uncensored", "keep_alive": 0, "prompt": ""}
    assert len(o.unloads) == 1
    assert all(b["keep_alive"] == "30m" and b["think"] is False and b["options"]["num_ctx"] == 8192
               for b in o.generate)
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["model"] == "qwen-uncensored" and len(data["calls"]) == total + 1 and data["chosen"] == res


def test_block_count_does_not_depend_on_a_big_context(fake, words):
    counts = {}
    for ctx in (8192, 16384, 32768):
        o = fake(moments=lambda ids, n: [])
        analyzer.find_highlights(words, num_ctx=ctx)
        counts[ctx] = len(o.blocks)
    assert counts[16384] == counts[32768] >= 3 and counts[8192] >= counts[16384]


def test_memory_share_is_logged_once_and_goes_to_the_report(fake, words, tmp_path, capsys):
    o = fake(moments=lambda ids, n: [])
    o.ps_size, o.ps_vram = 11 * 1024 ** 3, 9 * 1024 ** 3
    report = tmp_path / "r.json"
    analyzer.find_highlights(words, report_path=str(report))
    assert o.gets.count(analyzer.OLLAMA_BASE + "/api/ps") == 1, "asked after the first call only"
    out = capsys.readouterr().out
    assert "Нейросеть в памяти: 11.0 ГБ, на видеокарте 82%" in out and "на процессоре" in out
    assert json.loads(report.read_text(encoding="utf-8"))["memory"] == {"size_gb": 11.0, "vram_gb": 9.0, "gpu_percent": 82}


def test_memory_check_failure_does_not_break_the_analysis(fake, words, monkeypatch):
    o = fake(moments=lambda ids, n: [])
    real_get = o.get

    def get(url, **kw):
        if url.endswith("/api/ps"):
            raise httpx.ConnectError("no")
        return real_get(url, **kw)

    monkeypatch.setattr(analyzer.httpx, "get", get)
    assert analyzer.find_highlights(words) == [] and o.blocks


def test_one_stalled_part_is_skipped_but_the_rest_is_kept(fake, words):
    o = fake(moments=lambda ids, n: [moment(ids, 0.5)])
    o.queue.append(analyzer.Stalled("Нейросеть «m» замолчала посреди ответа"))   # the first part hangs
    res = analyzer.find_highlights(words, num_ctx=8192)
    assert res and len(o.blocks) >= 3


def test_all_parts_stalled_is_an_error(fake, words):
    o = fake()
    o.queue.extend(analyzer.Stalled("замолчала") for _ in range(10))
    with pytest.raises(AnalysisError, match="не смог разобрать серию"):
        analyzer.find_highlights(words, num_ctx=8192)
    assert len(o.unloads) == 1


def test_never_started_on_the_first_part_stops_at_once(fake, words):
    o = fake(moments=lambda ids, n: [moment(ids, 0.5)])
    o.queue.append(analyzer.NeverStarted("не начала отвечать за 15 мин"))
    with pytest.raises(AnalysisError, match="не начала отвечать"):
        analyzer.find_highlights(words, num_ctx=8192)
    assert len(o.blocks) == 1, "the other parts are not tried: they would hang the same way"
    assert len(o.unloads) == 1


def test_never_started_after_a_good_part_only_skips_that_part(fake, words):
    o = fake(moments=lambda ids, n: [moment(ids, 0.5)])
    o.queue.extend([None, analyzer.NeverStarted("не начала отвечать")])  # part 1 works, part 2 hangs
    res = analyzer.find_highlights(words, num_ctx=8192)
    assert res and len(o.blocks) >= 3


@pytest.mark.parametrize("err", [AnalysisError("Ollama не запущена"), AnalysisError("не установлена"),
                                 AnalysisError("Ollama не хватило памяти")])
def test_fatal_errors_still_stop_at_once(fake, words, err):
    o = fake(moments=lambda ids, n: [moment(ids, 0.5)])
    o.queue.append(err)
    with pytest.raises(AnalysisError) as e:
        analyzer.find_highlights(words, num_ctx=8192)
    assert e.value is err and len(o.blocks) == 1


def test_short_transcript_makes_no_calls(fake):
    o = fake()
    assert analyzer.find_highlights([{"word": " Привет.", "start": 0.0, "end": 0.5}]) == []
    assert not o.posts and not o.gets


def test_moment_from_overlap_found_by_two_blocks_is_one_clip(fake, words):
    lines = analyzer._split_lines(analyzer.clean_words(words))
    blocks = analyzer.plan_blocks(lines, 8192)
    shared = sorted({ln["i"] for ln in blocks[0]} & {ln["i"] for ln in blocks[1]})
    key = shared[len(shared) // 2]

    def moments(ids, n):
        if key not in ids:
            return []
        return [{"key_line": key, "first_line": key - 6, "last_line": key + 1, "category": "hype",
                 "why": "вызов", "score": 9 if n == 1 else 7, "title": f"Блок {n}"}]

    o = fake(moments=moments)
    res = analyzer.find_highlights(words, num_ctx=8192)
    assert len(res) == 1 and res[0]["title"] == "Блок 1", "the higher-scored twin wins"
    assert not [b for b in o.generate if "ranking" in b["format"]["properties"]], "one candidate: nothing to rank"


# ------------------------------------------------------------------ edge cases found in review

def test_dense_text_does_not_explode_into_hundreds_of_blocks():
    # very dense speech: a block by tokens is shorter than the usual 60 s overlap
    words, t = [], 0.0
    for n in range(700):
        for k in range(28):
            w = "сверхъестественный" + ("." if k == 27 else "")
            words.append({"word": " " + w, "start": t, "end": t + 0.07, "probability": 0.95})
            t += 0.074
    lines = analyzer._split_lines(words)
    blocks = analyzer.plan_blocks(lines, 8192)
    steps = [b[0]["start"] - a[0]["start"] for a, b in zip(blocks, blocks[1:])]
    assert min(steps) >= 0.5 * min(b[-1]["end"] - b[0]["start"] for b in blocks[:-1])
    assert {ln["i"] for blk in blocks for ln in blk} == {ln["i"] for ln in lines}


def test_failed_ranking_keeps_the_block_results(fake, words, monkeypatch):
    o = fake(moments=lambda ids, n: [moment(ids, 0.5)])
    blocks = len(analyzer.plan_blocks(analyzer._split_lines(analyzer.clean_words(words)), 8192))
    real_post = o.post

    def post(url, json=None, **kw):
        if json.get("keep_alive") != 0 and "ranking" in json["format"]["properties"]:
            o.posts.append(dict(json))
            return response(500, {"error": "model requires more system memory (20.1 GiB) than is available"})
        return real_post(url, json=json, **kw)


    monkeypatch.setattr(analyzer.httpx, "post", post)
    res = analyzer.find_highlights(words, num_ctx=8192)
    assert len(res) >= 2 and len(o.blocks) == blocks and len(o.unloads) == 1


def test_garbage_numbers_from_the_model_are_ignored(fake, words):
    bad = [{"key_line": float("inf"), "first_line": 1, "last_line": 2, "category": "hype", "why": "", "score": 9,
            "title": "x"}, "строка вместо объекта", {"key_line": "abc"}]
    o = fake(moments=lambda ids, n: bad + [moment(ids, 0.5)], ranking=lambda n: [float("inf"), 99, -1, "x", 0])
    assert analyzer.find_highlights(words)


# ------------------------------------------------------------------ cancel

def test_episode_is_read_in_short_parts_even_at_32k(fake, words):
    o = fake(moments=lambda ids, n: [moment(ids, 0.1), moment(ids, 0.5, score=9), moment(ids, 0.9, score=7)])
    res = analyzer.find_highlights(words, num_ctx=32768, max_clips=6)
    assert 3 <= len(o.blocks) <= 5 and len(res) >= 3
    assert all(len(prompt_line_ids(b["prompt"])) < len(analyzer._split_lines(analyzer.clean_words(words))) for b in o.blocks)


def test_cancel_interrupts_a_running_request(fake, words, monkeypatch):
    import threading
    import time as real_time
    o = fake()
    cancel, started, release = threading.Event(), threading.Event(), threading.Event()
    clients = []

    class SlowClient:
        def __init__(self, timeout=None, **kw):
            self.closed = threading.Event()
            clients.append(self)

        @contextlib.contextmanager
        def stream(self, method, url, json=None, **kw):
            o.posts.append(dict(json))
            started.set()
            release.wait(30)  # the model "thinks" until the test ends
            raise httpx.ReadError("connection closed")
            yield

        def close(self):
            self.closed.set()

    monkeypatch.setattr(analyzer.httpx, "Client", SlowClient)

    def press_cancel():
        started.wait(5)
        cancel.set()

    threading.Thread(target=press_cancel, daemon=True).start()
    t0 = real_time.time()
    try:
        with pytest.raises(Exception) as e:
            analyzer.find_highlights(words, cancel=cancel)
        assert type(e.value).__name__ in ("Cancelled", "_Cancelled")
        assert real_time.time() - t0 < 5, "cancel does not wait for the model"
        assert clients[0].closed.wait(2), "the connection is closed, so Ollama stops generating"
        assert len(o.generate) == 1 and len(o.unloads) == 1, "one interrupted call, then the unload"
    finally:
        release.set()


def test_cancel_event_that_is_not_set_changes_nothing(fake, words):
    import threading
    o = fake(moments=lambda ids, n: [moment(ids, 0.5)])
    assert analyzer.find_highlights(words, cancel=threading.Event())
    assert len(o.unloads) == 1
