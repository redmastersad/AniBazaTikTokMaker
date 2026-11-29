"""Review of AI moments before montage, plus the caches that make re-analysis and re-rendering cheap.

Pure Python: no ffmpeg, no Whisper, no AI model is touched here, so the logic is testable with mocks.

Caches (all under _tmp/, which is git-ignored):
  _tmp/transcripts/<key>.json  Whisper words of one source file; key = hash(path + size + mtime)
  _tmp/jobs/<key>.json         analysis of one source file: cleaned words + highlights + options signature
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time

from style import APP_DIR

TMP_DIR = os.path.join(APP_DIR, "_tmp")
MIN_CLIP = 1.0       # seconds; shorter than this is not a clip
MAX_CLIP = 600.0


# ------------------------------------------------------------------ cache keys and files
def source_key(path: str) -> str:
    """Stable id of a source file: changes when the file is replaced or edited (path + size + mtime)."""
    try:
        st = os.stat(path)
        size, mtime = st.st_size, int(st.st_mtime)
    except OSError:
        size, mtime = -1, -1
    raw = f"{os.path.normcase(os.path.abspath(path))}|{size}|{mtime}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _dir(sub: str) -> str:
    d = os.path.join(TMP_DIR, sub)
    os.makedirs(d, exist_ok=True)
    return d


def _read_json(path: str):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path: str, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def transcript_path(video_path: str, whisper_model: str = "") -> str:
    model = re.sub(r"[^\w.\-]+", "_", whisper_model or "any")[:30]
    return os.path.join(_dir("transcripts"), f"{source_key(video_path)}_{model}.json")


def load_transcript(video_path: str, whisper_model: str = ""):
    """Cached Whisper words for this exact file and model, or None (miss, other model, or the file changed)."""
    data = _read_json(transcript_path(video_path, whisper_model))
    if isinstance(data, dict) and isinstance(data.get("words"), list) and data["words"]:
        return data["words"]
    return None


def save_transcript(video_path: str, words: list, whisper_model: str = ""):
    if not words:
        return
    _write_json(transcript_path(video_path, whisper_model),
                {"path": os.path.abspath(video_path), "whisper_model": whisper_model, "saved": time.time(), "words": words})


def cleanup_frames(max_age_days: float = 7.0) -> int:
    """Deletes review preview frames (_tmp/frames) older than max_age_days. Returns how many were removed."""
    d = os.path.join(TMP_DIR, "frames")
    if not os.path.isdir(d):
        return 0
    limit, n = time.time() - max_age_days * 86400, 0
    for fn in os.listdir(d):
        p = os.path.join(d, fn)
        try:
            if os.path.isfile(p) and os.path.getmtime(p) < limit:
                os.remove(p)
                n += 1
        except OSError:
            pass
    return n


def job_cache_path(video_path: str) -> str:
    return os.path.join(_dir("jobs"), source_key(video_path) + ".json")


def options_signature(opts: dict, ai_model: str = "") -> str:
    """What decides which moments the analysis returns; a change means the cached highlights are stale."""
    keys = ("categories", "clip_min", "clip_max", "max_clips", "moments", "moments_plus_ai", "subs_file", "num_ctx")
    raw = json.dumps({k: opts.get(k) for k in keys} | {"ai_model": ai_model}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def save_job_cache(video_path: str, words_data: list, highlights: list, signature: str = "", status: str = "review"):
    _write_json(job_cache_path(video_path), {
        "path": os.path.abspath(video_path), "saved": time.time(), "signature": signature, "status": status,
        "words_data": words_data, "highlights": highlights,
    })


def load_job_cache(video_path: str):
    data = _read_json(job_cache_path(video_path))
    if isinstance(data, dict) and isinstance(data.get("words_data"), list):
        return data
    return None


def mark_job_cache(video_path: str, status: str):
    data = load_job_cache(video_path)
    if data:
        data["status"] = status
        _write_json(job_cache_path(video_path), data)


def find_source_path(source_name: str):
    """Full path of an old clip's source episode, found through the job caches (clips.json keeps only the file name)."""
    if not source_name:
        return None
    jobs_dir = _dir("jobs")
    def _mtime(f):
        try:
            return os.path.getmtime(os.path.join(jobs_dir, f))
        except OSError:  # the file vanished between listdir and stat
            return 0.0
    for fn in sorted(os.listdir(jobs_dir), key=lambda f: -_mtime(f)):
        data = _read_json(os.path.join(jobs_dir, fn))
        p = data.get("path") if isinstance(data, dict) else None
        if p and os.path.basename(p) == source_name and os.path.isfile(p):
            return p
    return None


# ------------------------------------------------------------------ time helpers
def parse_ts(text) -> float:
    """'83.5', '1:23.5', '0:01:23,5' -> seconds. Raises ValueError."""
    if isinstance(text, (int, float)):
        return float(text)
    t = str(text).strip().replace(",", ".")
    if not re.fullmatch(r"\d+(?::\d{1,2}){0,2}(?:\.\d+)?", t):
        raise ValueError(f"Не понял время «{text}». Пиши так: 1:23.5")
    sec = 0.0
    for part in t.split(":"):
        sec = sec * 60 + float(part)
    return sec


def text_for_range(words: list, start: float, end: float) -> str:
    """Transcript of [start, end]: words whose middle falls inside the range."""
    out = []
    for w in words or []:
        try:
            mid = (float(w["start"]) + float(w["end"])) / 2
        except (KeyError, TypeError, ValueError):
            continue
        if start <= mid <= end:
            tok = str(w.get("word", "")).strip()
            if tok:
                out.append(tok)
    return " ".join(out)


# ------------------------------------------------------------------ moments <-> edits
def moments_view(highlights: list, words: list) -> list:
    """Rows for the review screen; `id` is the index in the analysis result."""
    rows = []
    for i, h in enumerate(highlights):
        rows.append({
            "id": i, "include": True, "title": h.get("title", ""), "start": float(h["start"]), "end": float(h["end"]),
            "why": h.get("explanation", ""), "category": h.get("category", ""), "score": h.get("score", 3),
            "text": text_for_range(words, float(h["start"]), float(h["end"])),
        })
    return rows


def apply_edits(highlights: list, edits: list, duration: float = 0.0) -> list:
    """
    Turns the user's rows into the highlights to render. A row with a known `id` keeps the AI's data
    (why, category, score) and gets the new bounds/title; a row without one is a hand-added moment.
    Rows with include=False are dropped. Raises ValueError with a human readable message.
    """
    result = []
    for n, e in enumerate(edits or [], 1):
        if not e.get("include", True):
            continue
        start, end = parse_ts(e.get("start")), parse_ts(e.get("end"))
        if duration:
            end = min(end, duration)
        if start < 0 or end - start < MIN_CLIP:
            raise ValueError(f"Момент {n}: конец должен быть позже начала хотя бы на {MIN_CLIP:.0f} сек")
        if end - start > MAX_CLIP:
            raise ValueError(f"Момент {n}: длиннее 10 минут")
        if duration and start >= duration:
            raise ValueError(f"Момент {n}: начало за пределами серии")
        title = str(e.get("title") or "").strip()
        rid = e.get("id")
        if isinstance(rid, int) and 0 <= rid < len(highlights):
            h = dict(highlights[rid])
            if title and title != h.get("title"):
                h["overlay"] = title      # the AI title is also the on-screen title; an edited one replaces both
            h["title"] = title or h.get("title") or f"Момент {n}"
            h.setdefault("overlay", h["title"])
        else:
            h = {"title": title or "Свой момент", "overlay": title, "explanation": "Добавлено вручную",
                 "category": "manual", "score": 5}
        h["start"], h["end"] = round(start, 2), round(end, 2)
        result.append(h)
    if not result:
        raise ValueError("Выбери хотя бы один момент или нажми «Пропустить серию»")
    return result


# ------------------------------------------------------------------ the pause between analysis and montage
class ReviewGate:
    """A job waits on it after analysis; the UI submits the edited moments or skips the episode."""

    def __init__(self, highlights: list, words: list, duration: float = 0.0):
        self.highlights = highlights
        self.words = words
        self.duration = duration
        self._event = threading.Event()
        self.action = None       # "go" | "skip"
        self.result = None

    def view(self) -> list:
        return moments_view(self.highlights, self.words)

    def submit(self, edits: list):
        """Validates and releases the job. Raises ValueError if the edits are not renderable (the job keeps waiting)."""
        self.result = apply_edits(self.highlights, edits, self.duration)
        self.action = "go"
        self._event.set()

    def skip(self):
        self.action, self.result = "skip", None
        self._event.set()

    def wait(self, cancel=None):
        while not self._event.wait(0.3):
            if cancel is not None and cancel.is_set():
                from video_editor import Cancelled
                raise Cancelled()
        return self.action, self.result


def make_review_handler(job: dict, gates: dict, cancel=None):
    """
    Callback for process_video(on_review=...). Moves the job dict through running -> review -> running
    and returns the highlights to render (None = skip the episode). `gates` maps job id -> ReviewGate.
    """
    def on_review(highlights, words_data):
        gate = ReviewGate(highlights, words_data, job.get("duration") or 0.0)
        gates[job["id"]] = gate
        job["review"] = {"moments": gate.view()}
        job["status"] = "review"
        print("Жду проверки моментов: открой «Обработка»")
        try:
            action, result = gate.wait(cancel)
        finally:
            gates.pop(job["id"], None)
            job["review"] = None
        job["status"] = "running"
        if action == "skip":
            job["skipped"] = True
            return None
        return result
    return on_review
