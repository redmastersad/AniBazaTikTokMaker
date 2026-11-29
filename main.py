from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import threading
import time

from dotenv import load_dotenv

from analyzer import DEFAULT_MODEL, DEFAULT_NUM_CTX, AnalysisError, clean_words, find_highlights
import review
from manual import subtitles_to_words
from style import APP_DIR, normalize_style, resolve_logo
from subtitles import generate_ass_subtitles
from transcriber import transcribe_video
from video_editor import Cancelled, format_video

CLIPS_INDEX = "clips.json"
CLIPS_LOCK = threading.RLock()  # clips.json is read-modify-written by the worker, the UI and re-render

DEFAULT_OPTIONS = {
    "whisper_model": "large-v3",
    "categories": None,       # None -> analyzer defaults
    "clip_min": 25,
    "clip_max": 60,
    "max_clips": 6,
    "silence_gap": 2.0,
    "music_volume": -16.0,
    "mirror": True,
    "filters": True,
    "smart_crop": True,       # follow anime faces with the 9:16 window instead of a centre crop
    "duck_music": True,       # music sidechain-ducked under the dub voice (+ fade in/out)
    "codec": "auto",          # auto | nvenc | x264
    "quality": 20,            # CRF (x264) / CQ (NVENC), 16..28
    "cut_hardsubs": False,
    "hardsub_band": 20,
    "subs_file": None,        # ready .ass/.srt: used instead of Whisper
    "moments": None,          # typed timecodes [{start, end, title}]
    "moments_plus_ai": True,  # True: the AI still picks its moments too; False: only the typed ones
    "review_moments": False,  # pause after analysis so the user can edit the moments (needs on_review)
    "reuse_analysis": True,   # a saved analysis of the same file + options is reused (e.g. after closing the app)
    "num_ctx": DEFAULT_NUM_CTX,  # context window of the Ollama model (8192 / 16384 / 32768)
}


def get_subclips(words_data: list, start_time: float, end_time: float, max_silence: float = 2.0, remove_silence: bool = True) -> list:
    clip_words = [w for w in words_data if w['start'] >= start_time - 0.5 and w['end'] <= end_time + 0.5]
    if not clip_words or not remove_silence:
        return [(start_time, end_time)]

    subclips = []
    current_start = start_time
    for i in range(len(clip_words) - 1):
        w1 = clip_words[i]
        w2 = clip_words[i + 1]
        # If silence between words is greater than max_silence, cut it out
        if w2['start'] - w1['end'] > max_silence:
            subclips.append((current_start, w1['end'] + 0.5))
            current_start = max(w1['end'] + 0.5, w2['start'] - 0.3)
    subclips.append((current_start, end_time))

    valid_subclips = [(s, e) for s, e in subclips if e - s > 0.1]
    return valid_subclips or [(start_time, end_time)]


def parse_episode_name(path: str) -> tuple[str, str]:
    """'Магическая битва - 05.mkv' -> ('Магическая битва', '05')."""
    stem = os.path.splitext(os.path.basename(path))[0]
    clean = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", stem).replace("_", " ").replace(".", " ")
    m = re.search(r"^(.*?)[\s\-–—]*(?:s\d+\s*)?(?:ep?|серия|episode)?\s*(\d{1,4})\s*$", clean.strip(), re.I)
    if m and m.group(1).strip():
        return m.group(1).strip(" -–—"), m.group(2)
    return clean.strip(), ""


def read_clips_index(output_dir: str) -> list:
    try:
        with open(os.path.join(output_dir, CLIPS_INDEX), "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def write_clips_index(output_dir: str, items: list):
    path = os.path.join(output_dir, CLIPS_INDEX)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    for n in range(5):  # clips.json may be held for a moment by an antivirus / indexer (Windows)
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if n == 4:
                raise
            time.sleep(0.2)


HEAVY_LOCK = threading.Lock()  # one GPU/CPU-heavy stage at a time: Whisper, the AI model, ffmpeg (jobs and re-renders)
REPLACE_TRIES, REPLACE_PAUSE = 6, 0.7


@contextlib.contextmanager
def heavy(cancel=None):
    while not HEAVY_LOCK.acquire(timeout=0.3):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
    try:
        yield
    finally:
        HEAVY_LOCK.release()


def replace_with_retry(src: str, dst: str) -> bool:
    """os.replace that waits for a file held by a player / the upload / the video server (Windows). False if it never opened up."""
    for n in range(REPLACE_TRIES):
        try:
            os.replace(src, dst)
            return True
        except PermissionError:
            if n < REPLACE_TRIES - 1:
                time.sleep(REPLACE_PAUSE)
    return False


def update_clips_index(output_dir: str, fn):
    """Atomic read-modify-write of clips.json: fn(list) returns the new list."""
    with CLIPS_LOCK:
        items = fn(read_clips_index(output_dir))
        write_clips_index(output_dir, items)
        return items


def _wait_if_paused(pause, cancel):
    while pause is not None and pause.is_set():
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        time.sleep(0.3)
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def unique_output_path(output_dir: str, title: str, i: int = 0) -> str:
    safe_title = re.sub(r'[\/*?:"<>|]', "", title).strip()[:80] or f"Highlight_{i + 1}"
    path = os.path.join(output_dir, f"{safe_title}.mp4")
    counter = 1
    while os.path.exists(path):
        path = os.path.join(output_dir, f"{safe_title}_{counter}.mp4")
        counter += 1
    return path


def render_clip(video_path: str, final_output_path: str, words_data: list, h: dict, st: dict, opts: dict, *,
                logo_path=None, music_path=None, remove_silence: bool = True, tmp_dir: str, tag: str = "0",
                cancel=None, on_progress=None, side_ok: bool = False, out: dict | None = None) -> list:
    """Subtitles + one ffmpeg pass for one moment `h`. Writes to <file>.part and moves it over the target
    (an existing file is replaced, with retries). If the target stays busy and side_ok, the new clip is saved next
    to it as <name>_новый.mp4, the old file is untouched, and out["path"] says where the result is.
    Returns the subclips (their length is the clip duration)."""
    ass_path = os.path.join(tmp_dir, f"subs_{os.getpid()}_{tag}.ass")
    subclips = get_subclips(words_data, h['start'], h['end'], max_silence=float(opts["silence_gap"]),
                            remove_silence=remove_silence)
    generate_ass_subtitles(words_data, ass_path, subclips, style=st, title=h.get('overlay', h['title']),
                           hook=h.get("hook") or ("" if h.get("overlay") == "" else h["title"]))  # an empty overlay (own moment) burns nothing in
    part_path = final_output_path + ".part"
    try:
        format_video(video_path, part_path, subclips, logo_path=logo_path, music_path=music_path,
                     ass_path=ass_path, logo_box=st["logo"], music_volume_db=float(opts["music_volume"]),
                     mirror=bool(opts["mirror"]), filters=bool(opts["filters"]),
                     smart_crop=bool(opts["smart_crop"]), duck_music=bool(opts["duck_music"]),
                     codec=str(opts["codec"]), quality=int(opts["quality"]),
                     crop_bottom=float(opts["hardsub_band"]) / 100 if opts.get("cut_hardsubs") else 0.0, cancel=cancel,
                     on_progress=on_progress)
        if out is not None:
            out["path"] = final_output_path
        if not replace_with_retry(part_path, final_output_path):
            if not side_ok:
                raise PermissionError(f"Файл {os.path.basename(final_output_path)} занят другой программой")
            side = os.path.splitext(final_output_path)[0] + "_новый.mp4"
            if not replace_with_retry(part_path, side):
                raise PermissionError("Старый клип и «_новый» файл заняты другой программой. Закрой плеер и повтори")
            if out is not None:
                out["path"] = side
    except BaseException:
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        raise
    finally:
        if os.path.exists(ass_path):
            try:
                os.remove(ass_path)
            except OSError:
                pass
    return subclips


def make_entry(final_output_path: str, h: dict, subclips: list, video_path: str, show: str, episode: str) -> dict:
    return {
        "file": os.path.basename(final_output_path),
        "title": h['title'],
        "overlay": h.get("overlay", h['title']),   # text burned into the video ("" = nothing, e.g. an untitled own moment)
        "why": h.get("explanation", ""),
        "category": h.get("category", ""),
        "score": h.get("score", 3),
        "duration": round(sum(e - s for s, e in subclips), 1),
        "source": os.path.basename(video_path),
        "source_path": os.path.abspath(video_path),  # lets «Перемонтировать» find the episode again
        "show": show,
        "episode": episode,
        "start": h['start'],
        "end": h['end'],
        "created": time.time(),
    }


def rerender_clip(entry: dict, output_dir: str, start: float, end: float, title: str, *, style: dict | None = None,
                  options: dict | None = None, music_path: str | None = None, remove_silence: bool = True,
                  source_path: str | None = None, on_progress=None, cancel=None, notice=None) -> dict:
    """
    Re-renders one finished clip with new bounds/title and the CURRENT style, replacing the file and its
    clips.json entry. Uses the cached transcript; if there is none, transcribes again (and says so via notice()).
    Returns the new entry. Raises ValueError/FileNotFoundError with a human readable message.
    """
    opts = dict(DEFAULT_OPTIONS)
    opts.update(options or {})
    st = normalize_style(style)
    say = notice or print
    fn = os.path.basename(entry.get("file", ""))
    target = os.path.join(output_dir, fn)
    if not fn or not os.path.isfile(target):
        raise FileNotFoundError("Файл клипа не найден")
    video_path = source_path or entry.get("source_path") or ""
    if not os.path.isfile(video_path):
        video_path = review.find_source_path(entry.get("source", "")) or ""
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"Не нашёл исходную серию «{entry.get('source') or '?'}». Добавь её в очередь, чтобы программа запомнила путь")
    old_title = entry.get("title") or ""
    title = (title or "").strip() or old_title or "Клип"
    # keep what was burned in before (an untitled own moment has no on-screen title) unless the title was changed
    overlay = title if title != old_title else entry.get("overlay", title)
    if end - start < review.MIN_CLIP:
        raise ValueError("Конец должен быть позже начала")
    cached = review.load_job_cache(video_path)
    words_data = (cached or {}).get("words_data")  # already cleaned by process_video (or built from subtitles)
    if not words_data:
        words_data = review.load_transcript(video_path, opts["whisper_model"])
        if words_data:
            words_data = clean_words(words_data)
    if not words_data and not (cached and cached.get("words_data") == []):  # [] = a manual-timecodes run without subtitles
        if opts.get("subs_file"):
            words_data = subtitles_to_words(opts["subs_file"])
        else:
            say("Расшифровки этой серии нет в кэше: распознаю речь заново, это займёт время")
            with heavy(cancel):
                _, words_data = transcribe_video(video_path, model_size=opts["whisper_model"], cancel=cancel)
            review.save_transcript(video_path, words_data, opts["whisper_model"])
        words_data = clean_words(words_data)
    if words_data is None:  # own timecodes without subtitles: no transcript at all, render without subtitles
        words_data = []
    tmp_dir = os.path.join(APP_DIR, "_tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    h = {"start": float(start), "end": float(end), "title": title, "overlay": overlay,
         "explanation": entry.get("why", ""), "category": entry.get("category", ""), "score": entry.get("score", 3)}
    res = {}
    with heavy(cancel):
        subclips = render_clip(video_path, target, words_data, h, st, opts, logo_path=resolve_logo(st), music_path=music_path,
                               remove_silence=remove_silence, tmp_dir=tmp_dir, tag="re", cancel=cancel,
                               on_progress=on_progress, side_ok=True, out=res)
    final = res.get("path") or target
    new = dict(entry)
    new.update(make_entry(final, h, subclips, video_path, entry.get("show", ""), entry.get("episode", "")))
    if final != target:
        new["note"] = f"Старый файл был занят: новый клип сохранён как «{os.path.basename(final)}», старый не тронут"
        say(new["note"])
    new["created"] = entry.get("created", new["created"])
    new["rerendered"] = time.time()
    def _replace(items):
        items = [c for c in items if c.get("file") != new["file"] or c.get("file") == fn]  # no twin of a «_новый» file
        out = [new if c.get("file") == fn else c for c in items]
        return out if any(c.get("file") == fn for c in items) else out + [new]
    update_clips_index(output_dir, _replace)
    return new


def process_video(video_path: str, output_dir: str, logo_path: str = None, music_path: str = None,
                  remove_silence: bool = True, ai_model: str = DEFAULT_MODEL, style: dict | None = None,
                  options: dict | None = None, on_event=None, cancel=None, pause=None, on_review=None):
    """
    Full pipeline for one episode. Returns the list of generated clip paths.
    on_event(kind, data) reports progress to the app: step / moments / clip_start / clip_progress / clip_done.
    A "step" event of the AI step may carry "note": a short Russian status («часть 2 из 3 · осталось около 4 мин»).
    Raises analyzer.AnalysisError (Russian text) when the AI could not work; an empty list means it found nothing.
    """
    opts = dict(DEFAULT_OPTIONS)
    opts.update(options or {})
    st = normalize_style(style)
    if logo_path is None:
        logo_path = resolve_logo(st)
    emit = on_event or (lambda kind, data: None)

    print("\n=======================================================")
    print(f"        PROCESSING: {os.path.basename(video_path)}       ")
    print("=======================================================\n")

    show, episode = parse_episode_name(video_path)
    manual_moments = opts.get("moments") or None
    only_manual = bool(manual_moments) and not opts.get("moments_plus_ai", True)

    # 1. Transcribe (or take the ready subtitle file)
    print("\n--- Step 1: Transcription ---")
    emit("step", {"step": 0, "progress": 0})
    if opts.get("subs_file"):
        print(f"Using subtitles from {opts['subs_file']} instead of Whisper")
        words_data = subtitles_to_words(opts["subs_file"])
    elif only_manual and not st["subs"].get("visible", True):
        print("Manual timecodes and no subtitles: skipping Whisper")
        words_data = []
    else:
        words_data = review.load_transcript(video_path, opts["whisper_model"])  # same file + model: never run Whisper twice
        if words_data:
            print("Расшифровка взята из кэша, Whisper не запускаю")
        else:
            with heavy(cancel):
                _, words_data = transcribe_video(
                    video_path, model_size=opts["whisper_model"],
                    on_progress=lambda p: emit("step", {"step": 0, "progress": p}), cancel=cancel)
            review.save_transcript(video_path, words_data, opts["whisper_model"])
    emit("step", {"step": 0, "progress": 1, "words": len(words_data)})
    _wait_if_paused(pause, cancel)

    # 2. Analyze
    print("\n--- Step 2: AI Analysis ---")
    emit("step", {"step": 1, "progress": 0})
    if not only_manual and not opts.get("subs_file"):
        words_data = clean_words(words_data)  # drop Whisper junk («Субтитры сделал…») from subtitles too
    report = os.path.join(APP_DIR, "_tmp", "analysis_" + re.sub(r"[^\w\-]+", "_", f"{show}_{episode}")[:80] + ".json")
    highlights = []
    sig = review.options_signature(opts, ai_model)  # includes the model and num_ctx
    saved = review.load_job_cache(video_path) if opts.get("reuse_analysis", True) else None
    reused = bool(saved and saved.get("status") == "review" and saved.get("signature") == sig and saved.get("highlights"))
    if reused:
        print("Нашёл сохранённый анализ этой серии, ИИ не запускаю")
        highlights = saved["highlights"]
    if manual_moments and not reused:
        print(f"Using {len(manual_moments)} hand-typed timecodes" + (" only" if only_manual else " + AI moments"))
        highlights = [{
            "start": float(m["start"]), "end": float(m["end"]),
            "title": m.get("title") or f"{show} {episode} момент {n}".replace("  ", " ").strip(),
            "overlay": m.get("title") or "",
            "explanation": "Таймкоды вручную", "category": "manual", "score": 5,
        } for n, m in enumerate(manual_moments, 1)]
    ai_failed = False
    if not only_manual and not reused:
        ai_state = {"progress": 0.0, "note": ""}

        def _ai_progress(p):
            ai_state["progress"] = p
            emit("step", {"step": 1, "progress": p, "note": ai_state["note"]})

        def _ai_status(text):
            ai_state["note"] = text
            emit("step", {"step": 1, "progress": ai_state["progress"], "note": text})

        try:
            # the model is unloaded inside find_highlights, i.e. still under the lock: the next heavy stage
            # (Whisper / ffmpeg of another episode) must start with the video memory already free
            with heavy(cancel):
                ai = find_highlights(words_data, model_name=ai_model, categories=opts["categories"],
                                     min_len=opts["clip_min"], max_len=opts["clip_max"], max_clips=opts["max_clips"],
                                     video_path=video_path, report_path=report, cancel=cancel,
                                     num_ctx=opts.get("num_ctx") or DEFAULT_NUM_CTX,
                                     on_progress=_ai_progress, on_status=_ai_status)
        except AnalysisError as e:
            if not highlights:
                raise  # nothing to cut at all: the app shows this text as the job error (and nothing is cached)
            ai, ai_failed = [], True
            print(f"Ошибка ИИ: {e}")
            print("Нейросеть не сработала, режу только твои таймкоды.")
        # skip AI moments that mostly repeat a typed one
        for h in ai or []:
            if not any(min(h["end"], m["end"]) - max(h["start"], m["start"]) > 0.5 * (h["end"] - h["start"])
                       for m in highlights):
                highlights.append(h)
    emit("moments", {"moments": highlights})
    emit("step", {"step": 1, "progress": 1, "note": ""})
    if not highlights:
        print("ИИ не нашёл подходящих моментов в этой серии.")
        return []
    if ai_failed:
        # the AI failed and only the typed timecodes are cut: keep words and moments for the review screen and
        # re-render, but under a signature that never matches, so the next run asks the AI again
        sig += ":ai-failed"
    if not reused:
        review.save_job_cache(video_path, words_data, highlights, sig, "review")
    if on_review is not None and opts.get("review_moments"):
        print("\n--- Проверка моментов ---")
        chosen = on_review(highlights, words_data)
        if chosen is None:
            print("Серия пропущена пользователем")
            return []
        highlights = chosen
        review.save_job_cache(video_path, words_data, highlights, sig, "review")  # keep the edits if the app closes now
        emit("moments", {"moments": highlights})
    _wait_if_paused(pause, cancel)

    os.makedirs(output_dir, exist_ok=True)
    tmp_dir = os.path.join(APP_DIR, "_tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    generated_files = []

    # 3. Montage + subtitles (one ffmpeg pass per clip)
    print("\n--- Step 3: Video Processing ---")
    for i, h in enumerate(highlights):
        _wait_if_paused(pause, cancel)
        print(f"\nProcessing highlight {i + 1}: '{h['title']}'")
        emit("clip_start", {"index": i})
        emit("step", {"step": 2, "progress": i / len(highlights)})

        def _clip_progress(p, i=i):
            emit("clip_progress", {"index": i, "progress": p})
            emit("step", {"step": 2, "progress": (i + p) / len(highlights)})

        with heavy(cancel):
            final_output_path = unique_output_path(output_dir, h['title'], i)  # chosen under the lock: parallel jobs can't pick the same name
            subclips = render_clip(video_path, final_output_path, words_data, h, st, opts, logo_path=logo_path,
                                   music_path=music_path, remove_silence=remove_silence, tmp_dir=tmp_dir, tag=str(i),
                                   cancel=cancel, on_progress=_clip_progress)
        entry = make_entry(final_output_path, h, subclips, video_path, show, episode)
        update_clips_index(output_dir, lambda items: items + [entry])

        generated_files.append(final_output_path)
        emit("clip_done", {"index": i, "file": final_output_path, "entry": entry})

    review.mark_job_cache(video_path, "done")  # a finished episode is analysed again next time
    emit("step", {"step": 3, "progress": 1})
    print("\n=== All Done! ===")
    return generated_files


if __name__ == "__main__":
    load_dotenv()

    parser = argparse.ArgumentParser(description="AI TikTok Video Generator")
    parser.add_argument("video_path", help="Path to the input video file")
    parser.add_argument("--output", default="output", help="Output directory")
    args = parser.parse_args()

    if not os.path.exists(args.video_path):
        print(f"Error: Video file '{args.video_path}' not found.")
        exit(1)

    process_video(args.video_path, args.output)
