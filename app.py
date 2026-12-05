"""AniBaza TikTok Studio — desktop app (pywebview window + HTML UI in ./ui)."""
from __future__ import annotations

import base64
import collections
import copy
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid

import nowindow  # noqa: F401  (hide ffmpeg console windows; must come before ffmpeg)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(APP_DIR)  # ffmpeg filter paths are relative to the app folder

SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")
UPLOADS_FILE = os.path.join(APP_DIR, "uploads.json")
MUSIC_DIR = os.path.join(APP_DIR, "Assets", "Music")
LOG_FILE = os.path.join(APP_DIR, "app.log")


# ------------------------------------------------------------------ logging
class LogTee:
    """Keeps the last lines for the in-app journal, mirrors them to app.log and the console (if any)."""

    def __init__(self, original):
        self.original = original
        self.lines = collections.deque(maxlen=400)
        self.seq = 0
        self.lock = threading.Lock()
        self._partial = ""
        try:
            self.file = open(LOG_FILE, "a", encoding="utf-8")
        except Exception:
            self.file = None

    def write(self, msg):
        if self.original is not None:
            try:
                self.original.write(msg)
            except Exception:
                pass
        if self.file:
            try:
                self.file.write(msg)
                self.file.flush()
            except Exception:
                pass
        with self.lock:
            text = self._partial + msg
            parts = text.split("\n")
            self._partial = parts.pop()
            for p in parts:
                p = p.rstrip("\r")
                if p.strip():
                    self.seq += 1
                    self.lines.append((self.seq, time.strftime("%H:%M:%S"), p.strip()))

    def flush(self):
        if self.original is not None:
            try:
                self.original.flush()
            except Exception:
                pass

    def since(self, seq):
        with self.lock:
            return [{"seq": s, "t": t, "text": x} for s, t, x in self.lines if s > seq]


LOG = LogTee(sys.stdout)
sys.stdout = LOG
sys.stderr = LOG

try:
    import webview  # noqa: E402
except Exception as _e:  # pywebview missing or broken -> open the UI in Edge/browser instead
    webview = None
    print(f"pywebview недоступен ({_e}), открываю окно через браузер")

import style as style_mod  # noqa: E402
import tiktok_api  # noqa: E402
import tiktok_queue  # noqa: E402
from analyzer import (CATEGORIES, DEFAULT_CATEGORIES, DEFAULT_MODEL, DEFAULT_NUM_CTX, LEGACY_MODEL,  # noqa: E402
                      AnalysisError, migrate_default_model, normalize_num_ctx)
import analyzer  # noqa: E402
import review  # noqa: E402
from main import rerender_clip as render_one_clip  # noqa: E402
from main import (DEFAULT_OPTIONS, parse_episode_name, process_video,  # noqa: E402
                  read_clips_index, update_clips_index)
from media_server import MediaServer  # noqa: E402
from video_editor import Cancelled, grab_frame, probe_duration  # noqa: E402
from manual import SUBS_EXT, find_subtitles_for, parse_timecodes, subtitles_to_words  # noqa: E402

VIDEO_EXT = (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v")
AUDIO_EXT = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac")

DEFAULT_SETTINGS = {
    "out_dir": os.path.join(APP_DIR, "output"),
    "ollama_model": DEFAULT_MODEL,
    "num_ctx": DEFAULT_NUM_CTX,   # context window of the AI model: 8192 / 16384 / 32768
    "ctx_v2": False,              # the old 32768 default was moved to 16384 once (set True by load_settings)
    "model_migrated": False,      # an old llama3.1 setting was already moved to the new default once
    "whisper_model": "large-v3",
    "categories": list(DEFAULT_CATEGORIES),
    "clip_min": 25,
    "clip_max": 60,
    "max_clips": 6,
    "remove_silence": True,
    "silence_gap": 2.0,
    "music": "",
    "music_volume": -16.0,
    "mirror": True,
    "filters": True,
    "smart_crop": True,       # follow anime faces instead of a centre crop
    "duck_music": True,       # duck the music under the dub voice
    "codec": "auto",          # auto | nvenc | x264
    "quality": 20,            # CRF/CQ 16..28
    "review_moments": True,   # pause after the AI analysis so the moments can be checked and edited
    "cut_hardsubs": False,    # episode has subtitles burned into the picture: cut the bottom band
    "hardsub_band": 20,       # % of the frame height
    "app_music": True,        # background music of the window (Assets/AppMusic), toggled in the sidebar
    "app_music_volume": 0.3,
    "preset": "АниБаза",
    "style": copy.deepcopy(style_mod.DEFAULT_STYLE),
    "upload": {
        "title_tpl": "{название}",
        "desc_tpl": "Озвучка AniBaza. Смотри полностью на anibaza.com\n{тайтл}, {серия} серия\n#аниме #shorts",
        "visibility": "PUBLIC",
    },
    "tiktok": copy.deepcopy(tiktok_queue.DEFAULT_TT_SETTINGS),
}


def _open_path(path):
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def _data_uri(path, mime):
    with open(path, "rb") as f:
        return f"data:{mime};base64," + base64.b64encode(f.read()).decode()


def load_settings() -> dict:
    s = copy.deepcopy(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    # settings from the old customtkinter window
    if "out_path" in data and "out_dir" not in data:
        data["out_dir"] = data.pop("out_path")
    if "ai_model" in data and "ollama_model" not in data:
        data["ollama_model"] = data.pop("ai_model")
    if data.get("music") == "None":
        data["music"] = ""
    old_logo = data.pop("logo", None)
    for k in ("ui_lang",):
        data.pop(k, None)
    for k, v in data.items():
        if k == "style":
            s["style"] = style_mod.normalize_style(v)
        elif k in ("upload", "tiktok") and isinstance(v, dict):
            s[k].update(v)
        elif k in s:
            s[k] = v
    if old_logo and old_logo != "None" and "style" not in data:
        s["style"]["logo"]["file"] = old_logo
    if not s.get("out_dir"):
        s["out_dir"] = DEFAULT_SETTINGS["out_dir"]
    s["num_ctx"] = normalize_num_ctx(s.get("num_ctx"))
    if "ctx_v2" not in data:
        # one-time: 32k used to be the default and now only costs memory (the episode is read in 8-minute parts)
        if s["num_ctx"] == 32768:
            s["num_ctx"] = 16384
    s["ctx_v2"] = True
    if "ollama_model" not in data:
        s["model_migrated"] = True  # a fresh install already has the new default
    return s


def migrate_model_setting(s: dict) -> bool:
    """Settings saved by an older version say llama3.1: switch to the new default model once, and only if it
    is installed in Ollama (one quick request). Returns True if the settings changed."""
    if s.get("model_migrated"):
        return False
    if str(s.get("ollama_model", "")).removesuffix(":latest") != LEGACY_MODEL:
        s["model_migrated"] = True
        return True
    try:
        import httpx
        r = httpx.get("http://localhost:11434/api/tags", timeout=1.5)
        installed = [m["name"] for m in r.json().get("models", [])]
    except Exception:
        return False  # Ollama is off: try again on the next start
    new = migrate_default_model(s["ollama_model"], installed)
    if new == s["ollama_model"]:
        return False  # the new model is not installed (yet): keep llama3.1
    print(f"Нейросеть по умолчанию теперь {new} (было {s['ollama_model']}). Поменять можно в «Новой нарезке».")
    s["ollama_model"] = new
    s["model_migrated"] = True
    return True


def persist_ctx_migration(s: dict) -> bool:
    """True if settings.json on disk has no `ctx_v2` yet: the 32k -> 16k move is then written at once (bot.py
    reads the file too and must see 16384)."""
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            return "ctx_v2" not in json.load(f)
    except Exception:
        return True


def save_settings_file(s: dict):
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS_FILE)


# ------------------------------------------------------------------ system status
class SystemStatus:
    def __init__(self):
        self.data = {"gpu": None, "ollama": {"ok": False, "models": []}}
        self.lock = threading.Lock()
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            gpu = None
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip().splitlines()
                if out:
                    name, used, total, util = [x.strip() for x in out[0].split(",")]
                    gpu = {"name": name.replace("NVIDIA GeForce ", ""), "used": float(used) / 1024,
                           "total": float(total) / 1024, "util": int(float(util))}
            except Exception:
                pass
            ollama = {"ok": False, "models": []}
            try:
                import httpx
                r = httpx.get("http://localhost:11434/api/tags", timeout=2)
                ollama = {"ok": True, "models": sorted(m["name"].removesuffix(":latest") for m in r.json().get("models", []))}
            except Exception:
                pass
            with self.lock:
                self.data = {"gpu": gpu, "ollama": ollama}
            time.sleep(4)

    def get(self):
        with self.lock:
            return copy.deepcopy(self.data)


# ------------------------------------------------------------------ processing queue
STEP_WEIGHTS = (0.30, 0.30, 0.40)  # the AI step is slow with a big local model


class Jobs:
    def __init__(self, app):
        self.app = app
        self.items: list[dict] = []
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.pause = threading.Event()
        self.running = False
        self.current = None
        self.gates = {}  # job id -> review.ReviewGate while the job waits for the user's moment check

    def add(self, paths):
        added = []
        with self.lock:
            known = {j["path"] for j in self.items if j["status"] in ("queued", "running", "review")}
            subs = [p for p in paths if p and os.path.isfile(p) and p.lower().endswith(SUBS_EXT)]
            paths = [p for p in paths if p not in subs]
            for p in paths:
                if not p or not os.path.isfile(p) or not p.lower().endswith(VIDEO_EXT) or p in known:
                    continue
                show, ep = parse_episode_name(p)
                job = {
                    "id": uuid.uuid4().hex[:10], "path": p, "file": os.path.basename(p),
                    "show": show, "episode": ep, "size": os.path.getsize(p), "duration": 0,
                    "thumb": None, "status": "queued", "step": -1, "step_progress": 0.0,
                    "percent": 0.0, "moments": [], "clip_index": -1, "words": 0, "error": "", "note": "",
                    "started": None, "finished": None, "clips": 0, "review": None, "skipped": False,
                    # hand-made input: ready subtitles instead of Whisper, typed timecodes instead of the AI
                    "subs_file": find_subtitles_for(p), "timecodes": "", "manual": [], "manual_plus_ai": True,
                }
                self.items.append(job)
                added.append(job)
            self._attach_subs(subs)
        for job in added:
            threading.Thread(target=self._probe, args=(job,), daemon=True).start()
        return len(added)

    def _attach_subs(self, subs):
        """Dropped subtitle files go to the queued episode with the same name (or the only one waiting)."""
        queued = [j for j in self.items if j["status"] == "queued"]
        for sp in subs:
            stem = os.path.splitext(os.path.basename(sp))[0].lower()
            job = next((j for j in queued if os.path.splitext(j["file"])[0].lower() == stem), None)
            if job is None:
                show, ep = parse_episode_name(sp)
                job = next((j for j in queued if ep and (j["show"], j["episode"]) == (show, ep)), None)
            if job is None and len(queued) == 1:
                job = queued[0]
            if job is not None:
                job["subs_file"] = sp
                print(f"Субтитры {os.path.basename(sp)} -> {job['file']}")
            else:
                print(f"Не понял, к какой серии субтитры {os.path.basename(sp)}: нажми «Свои субтитры» у нужной серии")

    def _probe(self, job):
        job["duration"] = probe_duration(job["path"])
        os.makedirs(os.path.join(APP_DIR, "_tmp"), exist_ok=True)
        jpg = os.path.join(APP_DIR, "_tmp", f"thumb_{job['id']}.jpg")
        if grab_frame(job["path"], jpg, height=360):
            job["thumb"] = _data_uri(jpg, "image/jpeg")
            try:
                os.remove(jpg)
            except OSError:
                pass

    def remove(self, job_id):
        with self.lock:
            self.items = [j for j in self.items if not (j["id"] == job_id and j["status"] not in ("running", "review"))]

    def clear_finished(self):
        with self.lock:
            self.items = [j for j in self.items if j["status"] in ("queued", "running", "review")]

    def start(self):
        with self.lock:
            if self.running:
                return False
            if not any(j["status"] == "queued" for j in self.items):
                return False
            self.running = True
            self.cancel.clear()
            self.pause.clear()
        threading.Thread(target=self._worker, daemon=True).start()
        return True

    def _worker(self):
        """A job waiting for the user's moment check does not stop the queue: the next episode is transcribed and
        analysed meanwhile, and confirmed ones render as soon as they are confirmed. Heavy stages (Whisper, the AI
        model, ffmpeg) take main.HEAVY_LOCK, so only one of them runs at a time."""
        threads = []
        try:
            while not self.cancel.is_set():
                threads = [t for t in threads if t.is_alive()]
                with self.lock:
                    job = next((j for j in self.items if j["status"] == "queued"), None)
                    busy = any(j["status"] == "running" for j in self.items)
                    if job is not None and not busy:
                        job["status"] = "running"   # claimed
                if job is None and not threads:
                    break
                if job is None or busy:
                    time.sleep(0.3)
                    continue
                t = threading.Thread(target=self._run, args=(job,), daemon=True)
                threads.append(t)
                t.start()
            for t in threads:
                t.join()
        finally:
            with self.lock:
                self.running = False
                self.current = None
                if self.cancel.is_set():
                    for j in self.items:
                        if j["status"] == "queued":
                            j["status"] = "cancelled"

    def _run(self, job):
        s = self.app._settings
        job.update(status="running", started=time.time(), step=0, error="")
        self.current = job

        def on_event(kind, data):
            if kind == "step":
                job["step"] = data["step"]
                job["note"] = data.get("note", "") if data["step"] == 1 else ""
                job["step_progress"] = data["progress"]
                if "words" in data:
                    job["words"] = data["words"]
                step = min(data["step"], 2)
                job["percent"] = sum(STEP_WEIGHTS[:step]) + STEP_WEIGHTS[step] * data["progress"]
            elif kind == "moments":
                job["moments"] = [{
                    "title": m["title"], "start": m["start"], "end": m["end"], "why": m.get("explanation", ""),
                    "category": m.get("category", ""), "score": m.get("score", 3), "status": "queued", "progress": 0,
                } for m in data["moments"]]
            elif kind == "clip_start":
                job["clip_index"] = data["index"]
                if data["index"] < len(job["moments"]):
                    job["moments"][data["index"]]["status"] = "run"
            elif kind == "clip_progress":
                if data["index"] < len(job["moments"]):
                    job["moments"][data["index"]]["progress"] = data["progress"]
            elif kind == "clip_done":
                if data["index"] < len(job["moments"]):
                    job["moments"][data["index"]]["status"] = "done"
                job["clips"] += 1

        music = s.get("music") or ""
        music_path = None
        if music:
            music_path = music if os.path.isabs(music) else os.path.join(MUSIC_DIR, music)
            if not os.path.exists(music_path):
                music_path = None
        options = {k: s.get(k, v) for k, v in DEFAULT_OPTIONS.items()}
        options["subs_file"] = job.get("subs_file") if job.get("subs_file") and os.path.isfile(job["subs_file"]) else None
        options["moments"] = job.get("manual") or None
        options["moments_plus_ai"] = bool(job.get("manual_plus_ai", True))
        options["review_moments"] = bool(s.get("review_moments", True))
        try:
            process_video(job["path"], s["out_dir"], music_path=music_path, remove_silence=bool(s["remove_silence"]),
                          ai_model=s["ollama_model"], style=s["style"], options=options, on_event=on_event,
                          cancel=self.cancel, pause=self.pause,
                          on_review=review.make_review_handler(job, self.gates, self.cancel))
            job["status"] = "skipped" if job.get("skipped") else "done" if job["clips"] else "empty"
            job["percent"] = 1.0
        except Cancelled:
            job["status"] = "cancelled"
            print("Обработка отменена")
        except AnalysisError as e:
            # the AI could not work (Ollama off, no model, no memory...): the text is already for the user
            job["status"] = "error"
            job["error"] = str(e)[:600]
            print(f"Ошибка ИИ: {e}")
        except Exception as e:
            job["status"] = "error"
            job["error"] = str(e)[:400]
            traceback.print_exc()
        finally:
            job["finished"] = time.time()

    def snapshot(self):
        with self.lock:
            items = copy.deepcopy(self.items)
        now = time.time()
        for j in items:
            if j["status"] == "running" and j["started"] and j["percent"] > 0.03:
                elapsed = now - j["started"]
                j["eta"] = elapsed / j["percent"] - elapsed
        return {"running": self.running, "paused": self.pause.is_set(), "jobs": items}


# ------------------------------------------------------------------ upload queue
class Uploads:
    def __init__(self, app):
        self.app = app
        self.lock = threading.RLock()
        self.running = False
        try:
            with open(UPLOADS_FILE, "r", encoding="utf-8") as f:
                self.items = json.load(f)
            for it in self.items:
                if it["status"] == "running":
                    it["status"] = "queued"
        except Exception:
            self.items = []

    def _save(self):
        try:
            with open(UPLOADS_FILE, "w", encoding="utf-8") as f:
                json.dump(self.items[-300:], f, ensure_ascii=False, indent=1)
        except Exception as e:
            print(f"Could not save uploads: {e}")

    @staticmethod
    def render(tpl: str, entry: dict) -> str:
        values = {
            "название": entry.get("title", ""),
            "тайтл": entry.get("show", ""),
            "серия": entry.get("episode", ""),
        }
        out = tpl or ""
        for k, v in values.items():
            out = out.replace("{" + k + "}", str(v))
        return out.strip()

    def enqueue(self, files):
        s = self.app._settings
        index = {c["file"]: c for c in read_clips_index(s["out_dir"])}
        with self.lock:
            for fn in files:
                entry = index.get(fn, {"file": fn, "title": os.path.splitext(fn)[0]})
                self.items.append({
                    "id": uuid.uuid4().hex[:10],
                    "path": os.path.join(s["out_dir"], fn), "file": fn,
                    "title": self.render(s["upload"]["title_tpl"], entry)[:100],
                    "description": self.render(s["upload"]["desc_tpl"], entry),
                    "visibility": s["upload"].get("visibility", "PUBLIC"),
                    "status": "queued", "detail": "", "link": None, "added": time.time(),
                })
            self._save()

    def update(self, item_id, fields):
        with self.lock:
            for it in self.items:
                if it["id"] == item_id and it["status"] != "running":
                    for k in ("title", "description", "visibility"):
                        if k in fields:
                            it[k] = fields[k]
                    if fields.get("retry"):
                        it["status"], it["detail"] = "queued", ""
            self._save()

    def remove(self, item_id):
        with self.lock:
            self.items = [it for it in self.items if not (it["id"] == item_id and it["status"] != "running")]
            self._save()

    def clear_done(self):
        with self.lock:
            self.items = [it for it in self.items if it["status"] != "done"]
            self._save()

    def start(self):
        with self.lock:
            if self.running:
                return
            self.running = True
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        import uploader
        try:
            while True:
                with self.lock:
                    it = next((x for x in self.items if x["status"] == "queued"), None)
                    if it:
                        it["status"] = "running"
                if not it:
                    break
                try:
                    def status(text, it=it):
                        it["detail"] = text
                    link = uploader.upload(it["path"], it["title"], it["description"], it["visibility"], status)
                    it.update(status="done", detail="", link=link)
                except Exception as e:
                    it.update(status="error", detail=str(e).splitlines()[0][:200] if str(e) else "Ошибка")
                    traceback.print_exc()
                with self.lock:
                    self._save()
        finally:
            self.running = False

    def snapshot(self):
        with self.lock:
            return {"running": self.running, "items": copy.deepcopy(self.items)}


# ------------------------------------------------------------------ JS API
class Api:
    def __init__(self):
        self._settings = load_settings()
        self._sys = SystemStatus()
        self._jobs = Jobs(self)
        self._uploads = Uploads(self)
        self._tiktok = tiktok_queue.TikTokQueue(self)
        self._window = None
        self._thumb_cache = {}
        self._thumb_lock = threading.Lock()
        self._media = MediaServer(lambda: self._settings["out_dir"])
        self._frame_sem = threading.Semaphore(2)
        self._rr = {"status": "idle"}  # state of the single running «Перемонтировать»
        self._rr_cancel = threading.Event()
        try:
            review.cleanup_frames(7)
        except Exception as e:
            print(f"Не удалось почистить кадры проверки: {e}")
        self._rr_lock = threading.Lock()

    # --- boot
    def init(self):
        if migrate_model_setting(self._settings) | persist_ctx_migration(self._settings):
            save_settings_file(self._settings)
        return {
            "settings": self._settings,
            "presets": style_mod.load_presets(),
            "builtin_presets": list(style_mod.BUILTIN_PRESETS.keys()),
            "fonts": style_mod.list_fonts(),
            "logos": self._logos(),
            "music": self._music(),
            "categories": [{"id": k, "label": v[0]} for k, v in CATEGORIES.items()],
            "channel": self._channel(),
        }

    def _logos(self):
        os.makedirs(style_mod.LOGOS_DIR, exist_ok=True)
        return [f for f in sorted(os.listdir(style_mod.LOGOS_DIR)) if f.lower().endswith(".png")]

    def _music(self):
        os.makedirs(MUSIC_DIR, exist_ok=True)
        return [f for f in sorted(os.listdir(MUSIC_DIR)) if f.lower().endswith(AUDIO_EXT)]

    def _channel(self):
        import uploader
        return uploader.channel_name()

    def font_data(self, file):
        path = os.path.join(style_mod.FONTS_DIR, os.path.basename(file))
        mime = "font/otf" if path.lower().endswith(".otf") else "font/ttf"
        return _data_uri(path, mime) if os.path.exists(path) else None

    def logo_data(self, name):
        path = style_mod.resolve_logo({"logo": {"visible": True, "file": name}})
        return _data_uri(path, "image/png") if path else None

    def app_music(self):
        """Background music of the window itself: the first audio file in Assets/AppMusic (not in git)."""
        folder = os.path.join(APP_DIR, "Assets", "AppMusic")
        try:
            files = sorted(f for f in os.listdir(folder) if f.lower().endswith(AUDIO_EXT))
        except OSError:
            return None
        if not files:
            return None
        ext = os.path.splitext(files[0])[1].lower()
        mime = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
                ".wav": "audio/wav", ".flac": "audio/flac"}.get(ext, "audio/mpeg")
        return {"name": os.path.splitext(files[0])[0], "uri": _data_uri(os.path.join(folder, files[0]), mime)}

    def system(self):
        d = self._sys.get()
        o = d.get("ollama") or {}
        # the model the analysis would really use (the chosen one or the fallback), from the cached model list
        d["model_effective"] = (analyzer.effective_model(self._settings.get("ollama_model"), o.get("models") or [])
                                if o.get("ok") else None)
        return d

    # --- auto-update (the update itself runs in run_tiktok_ai.bat before the window opens)
    def update_info(self):
        now = time.time()
        cached = getattr(self, "_upd", None)
        if cached and now - cached["checked"] < 1800:
            return cached
        import updater
        avail, loc, rem = updater.update_available()
        self._upd = {"checked": now, "available": avail, "version": (loc or "")[:7], "remote": (rem or "")[:7]}
        try:
            with open(os.path.join(APP_DIR, "_tmp", "updated.json"), "r", encoding="utf-8") as f:
                self._upd["just_updated"] = json.load(f).get("files", [])
            os.remove(os.path.join(APP_DIR, "_tmp", "updated.json"))
        except (OSError, ValueError):
            pass
        return self._upd

    def update_now(self):
        """Restarts through run_tiktok_ai.bat, which downloads the update first."""
        if self._jobs.running:
            return {"error": "Дождись конца нарезки или отмени её"}
        if self._rr.get("status") == "running":
            return {"error": "Идёт перемонтаж клипа: дождись конца или отмени его"}
        bat = os.path.join(APP_DIR, "run_tiktok_ai.bat")
        if not sys.platform.startswith("win") or not os.path.exists(bat):
            return {"error": "Перезапусти программу вручную"}
        subprocess.Popen(["cmd", "/c", bat], cwd=APP_DIR, creationflags=subprocess.CREATE_NEW_CONSOLE)
        threading.Timer(0.8, lambda: os._exit(0)).start()
        return {"ok": True}

    # --- settings & presets
    def save_settings(self, settings):
        merged = copy.deepcopy(self._settings)
        for k, v in (settings or {}).items():
            if k == "style":
                merged["style"] = style_mod.normalize_style(v)
            elif k in ("upload", "tiktok") and isinstance(v, dict):
                merged[k].update(v)
            elif k == "num_ctx":
                merged[k] = normalize_num_ctx(v)
            elif k == "ollama_model":
                if v != merged.get(k):
                    merged["model_migrated"] = True  # the user picked a model: never switch it for them again
                merged[k] = v
            elif k == "ctx_v2":
                merged[k] = bool(v) or merged.get(k, False)
            elif k == "model_migrated":
                merged[k] = bool(v) or merged.get(k, False)
            elif k in DEFAULT_SETTINGS:
                merged[k] = v
        self._settings = merged
        save_settings_file(merged)
        return True

    def save_preset(self, name, style):
        name = (name or "").strip()[:40]
        if not name:
            return {"error": "Пустое имя"}
        if name in style_mod.BUILTIN_PRESETS:
            return {"error": "Это имя занято встроенным пресетом"}
        style_mod.save_user_preset(name, style)
        return {"presets": style_mod.load_presets()}

    def delete_preset(self, name):
        if name in style_mod.BUILTIN_PRESETS:
            return {"error": "Встроенный пресет нельзя удалить"}
        style_mod.delete_user_preset(name)
        return {"presets": style_mod.load_presets()}

    # --- dialogs
    def _dialog(self, kind, types=(), multiple=False):
        if webview is None or self._window is None:
            return _tk_dialog(kind, types, multiple)
        kind = {"open": getattr(getattr(webview, "FileDialog", None), "OPEN", None) or webview.OPEN_DIALOG,
                "folder": getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or webview.FOLDER_DIALOG}[kind]
        w = self._window
        res = w.create_file_dialog(kind, allow_multiple=multiple, file_types=types)
        if not res:
            return []
        return list(res) if isinstance(res, (list, tuple)) else [res]

    def pick_videos(self):
        paths = self._dialog("open", ("Видео (*.mp4;*.mkv;*.mov;*.avi;*.webm)", "Все файлы (*.*)"), True)
        return self._jobs.add(paths)

    def add_paths(self, paths):
        return self._jobs.add(paths or [])

    def pick_out_dir(self):
        res = self._dialog("folder")
        if res:
            self.save_settings({"out_dir": res[0]})
            return res[0]
        return None

    def pick_logo(self):
        res = self._dialog("open", ("PNG (*.png)",))
        if not res:
            return None
        dst = os.path.join(style_mod.LOGOS_DIR, os.path.basename(res[0]))
        if os.path.abspath(dst) != os.path.abspath(res[0]):
            shutil.copyfile(res[0], dst)
        return {"logos": self._logos(), "name": os.path.basename(dst)}

    def pick_music(self):
        res = self._dialog("open", ("Аудио (*.mp3;*.wav;*.m4a;*.aac;*.ogg;*.flac)",))
        if not res:
            return None
        dst = os.path.join(MUSIC_DIR, os.path.basename(res[0]))
        if os.path.abspath(dst) != os.path.abspath(res[0]):
            shutil.copyfile(res[0], dst)
        return {"music": self._music(), "name": os.path.basename(dst)}

    def pick_font(self):
        res = self._dialog("open", ("Шрифты (*.ttf;*.otf)",))
        if not res:
            return None
        try:
            info = style_mod.import_font(res[0])
        except Exception as e:
            return {"error": str(e)}
        return {"fonts": style_mod.list_fonts(), "name": info["name"]}

    def system_fonts(self):
        return style_mod.list_system_fonts()

    def add_system_font(self, path):
        allowed = [os.path.abspath(f["path"]) for f in style_mod.list_system_fonts()]
        if os.path.abspath(path or "") not in allowed:
            return {"error": "Шрифт не найден"}
        try:
            info = style_mod.import_font(path)
        except Exception as e:
            return {"error": str(e)}
        return {"fonts": style_mod.list_fonts(), "name": info["name"]}

    # --- hand-made input per episode
    def _job(self, job_id):
        return next((j for j in self._jobs.items if j["id"] == job_id and j["status"] == "queued"), None)

    def job_pick_subs(self, job_id):
        job = self._job(job_id)
        if not job:
            return {"error": "Серия уже в работе"}
        res = self._dialog("open", ("Субтитры (*.ass;*.ssa;*.srt;*.vtt)", "Все файлы (*.*)"))
        if not res:
            return None
        try:
            words = subtitles_to_words(res[0])
        except Exception as e:
            return {"error": f"Не получилось прочитать субтитры: {e}"}
        job["subs_file"] = res[0]
        return {"file": os.path.basename(res[0]), "words": len(words)}

    def job_clear_subs(self, job_id):
        job = self._job(job_id)
        if job:
            job["subs_file"] = None

    def job_set_timecodes(self, job_id, text, plus_ai=True):
        job = self._job(job_id)
        if not job:
            return {"error": "Серия уже в работе"}
        moments, errors = parse_timecodes(text or "", job.get("duration") or 0)
        if errors:
            return {"errors": errors}
        job["timecodes"] = (text or "").strip()
        job["manual"] = moments
        job["manual_plus_ai"] = bool(plus_ai)
        return {"count": len(moments)}

    # --- processing
    def queue_remove(self, job_id):
        self._jobs.remove(job_id)

    def queue_clear_finished(self):
        self._jobs.clear_finished()

    def start(self, settings=None):
        if settings:
            self.save_settings(settings)
        os.makedirs(self._settings["out_dir"], exist_ok=True)
        return self._jobs.start()

    def pause(self):
        self._jobs.pause.set()
        print("Пауза: остановлюсь после текущего шага")

    def resume(self):
        self._jobs.pause.clear()
        print("Продолжаю")

    def cancel(self):
        self._jobs.cancel.set()
        self._jobs.pause.clear()

    def progress(self, log_since=0):
        snap = self._jobs.snapshot()
        snap["log"] = LOG.since(int(log_since or 0))
        snap["uploads"] = self._uploads.snapshot()
        snap["tiktok"] = self._tiktok.snapshot()
        snap["rerender"] = dict(self._rr)
        return snap

    # --- clips
    def _thumb(self, out_dir, fn):
        with self._thumb_lock:
            return self._thumb_locked(out_dir, fn)

    def _thumb_locked(self, out_dir, fn):
        path = os.path.join(out_dir, fn)
        key = (path, os.path.getmtime(path))
        if key in self._thumb_cache:
            return self._thumb_cache[key]
        tdir = os.path.join(out_dir, ".thumbs")
        os.makedirs(tdir, exist_ok=True)
        jpg = os.path.join(tdir, os.path.splitext(fn)[0] + ".jpg")
        if not os.path.exists(jpg) or os.path.getmtime(jpg) < os.path.getmtime(path):
            grab_frame(path, jpg, at=None, height=480)
        uri = _data_uri(jpg, "image/jpeg") if os.path.exists(jpg) else None
        self._thumb_cache[key] = uri
        return uri

    def clips(self):
        out_dir = self._settings["out_dir"]
        items = [c for c in read_clips_index(out_dir) if os.path.exists(os.path.join(out_dir, c["file"]))]
        known = {c["file"] for c in items}
        if os.path.isdir(out_dir):  # clips made by the old version have no metadata
            for fn in os.listdir(out_dir):
                if fn.lower().endswith(".mp4") and fn not in known and not fn.startswith("temp_"):
                    p = os.path.join(out_dir, fn)
                    items.append({"file": fn, "title": os.path.splitext(fn)[0], "score": 0, "category": "",
                                  "duration": probe_duration(p), "source": "", "show": "", "episode": "",
                                  "created": os.path.getmtime(p)})
        items.sort(key=lambda c: -c.get("created", 0))
        uploaded = {u["file"]: u["status"] for u in self._uploads.items}
        on_tt = {it["path"]: it["status"] for it in self._tiktok.items}
        for c in items:
            c["thumb"] = self._thumb(out_dir, c["file"])
            c["upload"] = uploaded.get(c["file"])
            c["tiktok"] = on_tt.get(os.path.join(out_dir, c["file"]))
            c["url"] = self._media.url_for(c["file"])
        return {"out_dir": out_dir, "items": items}

    def open_clip(self, fn):
        _open_path(os.path.join(self._settings["out_dir"], os.path.basename(fn)))

    def open_folder(self):
        os.makedirs(self._settings["out_dir"], exist_ok=True)
        _open_path(self._settings["out_dir"])

    def delete_clips(self, files):
        out_dir = self._settings["out_dir"]
        files = {os.path.basename(f) for f in files or []}
        for fn in files:
            for p in (os.path.join(out_dir, fn), os.path.join(out_dir, ".thumbs", os.path.splitext(fn)[0] + ".jpg")):
                try:
                    os.remove(p)
                except OSError:
                    pass
        update_clips_index(out_dir, lambda items: [c for c in items if c["file"] not in files])
        return True

    def set_clip_title(self, fn, title):
        """Edits the clip title in clips.json (used by the upload templates). The picture keeps its old
        on-screen title until the clip is re-rendered."""
        out_dir = self._settings["out_dir"]
        fn, title = os.path.basename(fn or ""), (title or "").strip()[:100]
        if not title:
            return {"error": "Название не может быть пустым"}
        path = os.path.join(out_dir, fn)
        if not os.path.isfile(path):
            return {"error": "Клип не найден"}

        def _set(items):
            for c in items:
                if c.get("file") == fn:
                    c["title"] = title
                    return items
            # a clip from the old version has no entry yet
            return items + [{"file": fn, "title": title, "score": 0, "category": "", "source": "", "show": "",
                             "episode": "", "duration": probe_duration(path), "created": os.path.getmtime(path)}]
        update_clips_index(out_dir, _set)
        return {"title": title}

    def rerender_clip(self, fn, start, end, title):
        """Re-renders one clip (new bounds/title, current style) in the background; progress()["rerender"] shows how it goes."""
        out_dir = self._settings["out_dir"]
        fn = os.path.basename(fn or "")
        entry = next((c for c in read_clips_index(out_dir) if c.get("file") == fn), None)
        if not entry:
            return {"error": "Для этого клипа нет данных о моменте (он сделан старой версией)"}
        try:
            start, end = review.parse_ts(start), review.parse_ts(end)
        except ValueError as e:
            return {"error": str(e)}
        if end - start < review.MIN_CLIP:
            return {"error": "Конец должен быть позже начала"}
        s = self._settings
        music_path = None
        if s.get("music"):
            p = s["music"] if os.path.isabs(s["music"]) else os.path.join(MUSIC_DIR, s["music"])
            music_path = p if os.path.exists(p) else None
        options = {k: s.get(k, v) for k, v in DEFAULT_OPTIONS.items()}
        with self._rr_lock:
            if self._rr.get("status") == "running":
                return {"error": "Уже идёт перемонтаж другого клипа"}
            self._rr_cancel = cancel = threading.Event()
            self._rr = {"status": "running", "file": fn, "title": title or entry.get("title", ""), "progress": 0.0,
                        "notice": "", "error": ""}

        def work():
            try:
                new = render_one_clip(entry, out_dir, start, end, title, style=s["style"], options=options, music_path=music_path,
                                      remove_silence=bool(s["remove_silence"]), cancel=cancel,
                                      on_progress=lambda p: self._rr.update(progress=p),
                                      notice=lambda m: (print(m), self._rr.update(notice=m)))
                self._rr.update(status="done", progress=1.0, message=new.get("note", ""), file=new["file"])
            except Cancelled:  # render_clip has already removed the .part file; the old clip is untouched
                self._rr.update(status="cancelled", error="")
            except Exception as e:
                traceback.print_exc()
                self._rr.update(status="error", error=str(e)[:300] or "Не получилось")
        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def rerender_cancel(self):
        """Stops the running «Перемонтировать» (the old clip stays as it was)."""
        with self._rr_lock:
            if self._rr.get("status") != "running":
                return False
            self._rr_cancel.set()
        return True

    # --- review of the AI moments before montage
    def review_text(self, job_id, start, end):
        gate = self._jobs.gates.get(job_id)
        try:
            return review.text_for_range(gate.words, review.parse_ts(start), review.parse_ts(end)) if gate else ""
        except ValueError:
            return ""

    def review_frame(self, job_id, t):
        """A small JPEG (data URI) of the source episode at second `t`: one cheap ffmpeg frame grab."""
        job = next((j for j in self._jobs.items if j["id"] == job_id), None)
        if not job or job["status"] != "review":
            return None
        try:
            t = max(0.0, float(t))
        except (TypeError, ValueError):
            return None
        if job.get("duration"):
            t = min(t, max(0.0, job["duration"] - 0.2))
        d = os.path.join(review.TMP_DIR, "frames")
        os.makedirs(d, exist_ok=True)
        jpg = os.path.join(d, f"{review.source_key(job['path'])}_{int(t * 10)}.jpg")
        with self._frame_sem:
            if not os.path.exists(jpg):
                grab_frame(job["path"], jpg, at=t, height=200)
        return _data_uri(jpg, "image/jpeg") if os.path.exists(jpg) else None

    def review_submit(self, job_id, moments):
        gate = self._jobs.gates.get(job_id)
        if not gate:
            return {"error": "Серия уже не ждёт проверки"}
        try:
            gate.submit(moments or [])
        except ValueError as e:
            return {"error": str(e)}
        return {"ok": True}

    def review_skip(self, job_id):
        gate = self._jobs.gates.get(job_id)
        if gate:
            gate.skip()
        return bool(gate)

    # --- uploads
    def yt_login(self):
        import uploader
        try:
            return {"channel": uploader.login()}
        except Exception as e:
            return {"error": str(e)}

    def upload_enqueue(self, files, start=True):
        self._uploads.enqueue(files or [])
        if start:
            self._uploads.start()
        return True

    def upload_start(self):
        self._uploads.start()

    def upload_update(self, item_id, fields):
        self._uploads.update(item_id, fields or {})
        if (fields or {}).get("retry"):
            self._uploads.start()

    def upload_remove(self, item_id):
        self._uploads.remove(item_id)

    def upload_clear_done(self):
        self._uploads.clear_done()

    def open_url(self, url):
        if str(url).startswith("https://"):
            import webbrowser
            webbrowser.open(url)

    # --- TikTok (official Content Posting API)
    def tt_account(self, refresh=False):
        return self._tiktok.account_info(bool(refresh))

    def tt_save_keys(self, key, secret):
        key, secret = (key or "").strip(), (secret or "").strip()
        if not key or not secret:
            return {"error": "Нужны оба ключа"}
        tiktok_api.save_keys(key, secret)
        tiktok_api.logout()
        return self._tiktok.account_info(True)

    def tt_login(self):
        return self._tiktok.login()

    def tt_logout(self):
        tiktok_api.logout()
        return self._tiktok.account_info(True)

    def tt_add_clips(self, files, start=True):
        out_dir = self._settings["out_dir"]
        n = self._tiktok.add_files([os.path.join(out_dir, os.path.basename(f)) for f in files or []], "clips")
        if start and n:
            self._tiktok.start()
        return n

    def tt_add_folder(self, start=False):
        res = self._dialog("folder")
        if not res:
            return None
        n = self._tiktok.add_folder(res[0])
        if start and n:
            self._tiktok.start()
        return n

    def tt_add_files(self, start=False):
        paths = self._dialog("open", ("Видео (*.mp4;*.mov;*.webm)", "Все файлы (*.*)"), True)
        n = self._tiktok.add_files(paths, "folder")
        if start and n:
            self._tiktok.start()
        return n

    def tt_add_gdrive(self, url):
        return self._tiktok.add_gdrive(url)

    def tt_start(self):
        self._tiktok.start()

    def tt_stop(self):
        self._tiktok.stop()

    def tt_update(self, item_id, fields):
        self._tiktok.update(item_id, fields or {})
        if (fields or {}).get("retry"):
            self._tiktok.start()

    def tt_remove(self, item_id):
        self._tiktok.remove(item_id)

    def tt_clear_done(self):
        self._tiktok.clear_done()


_TK_LOCK = threading.Lock()


def _tk_dialog(kind, types=(), multiple=False):
    """File dialogs for browser mode (no pywebview): plain Windows dialogs via tkinter."""
    import re
    import tkinter as tk
    from tkinter import filedialog
    filetypes = []
    for t in types:
        m = re.match(r"^(.*?)\s*\((.*)\)$", t)
        if m:
            filetypes.append((m.group(1), " ".join(m.group(2).split(";"))))
    with _TK_LOCK:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            if kind == "folder":
                res = filedialog.askdirectory(parent=root)
                return [res] if res else []
            if multiple:
                res = filedialog.askopenfilenames(parent=root, filetypes=filetypes or [("Все файлы", "*.*")])
                return [os.path.normpath(p) for p in res] if res else []
            res = filedialog.askopenfilename(parent=root, filetypes=filetypes or [("Все файлы", "*.*")])
            return [os.path.normpath(res)] if res else []
        finally:
            root.destroy()


def _bind_drop(window, api):
    """Drag & drop of video files from Explorer onto the window."""
    try:
        from webview.dom import DOMEventHandler

        def on_drop(e):
            files = (e.get("dataTransfer") or {}).get("files") or []
            paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
            if paths:
                api._jobs.add(paths)

        window.dom.document.events.dragover += DOMEventHandler(lambda e: None, True, True)
        window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
    except Exception as e:
        print(f"Drag & drop unavailable: {e}")


def _find_edge():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")
            if os.path.exists(p):
                return p
    return None


def run_browser_mode(api, port=0):
    """Serves ui/ and the Api over HTTP on 127.0.0.1 and opens it in an Edge app window (or the default browser).
    Exits when the page stops polling for a while (window closed)."""
    import secrets
    import webbrowser
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    token = secrets.token_hex(16)
    ui_dir = os.path.join(APP_DIR, "ui")
    last_seen = {"t": time.time(), "connected": False}

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=ui_dir, **k)

        def log_message(self, *a):
            pass

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def do_POST(self):
            name = self.path.split("?")[0].rsplit("/", 1)[-1]
            # custom header -> other web pages can't call us (CORS preflight is never answered)
            if self.headers.get("X-Studio-Token") != token or name.startswith("_") or not callable(getattr(api, name, None)):
                self.send_error(403)
                return
            last_seen["t"] = time.time()
            last_seen["connected"] = True
            try:
                length = int(self.headers.get("Content-Length") or 0)
                args = json.loads(self.rfile.read(length) or b"[]")
                res = getattr(api, name)(*args)
                body = json.dumps(res, ensure_ascii=False).encode("utf-8")
            except Exception as e:
                traceback.print_exc()
                body = json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html?bridge={token}"
    print(f"Окно открыто в браузере: {url.split('?')[0]}")
    edge = _find_edge()
    if edge:
        subprocess.Popen([edge, f"--app={url}", "--window-size=1380,880",
                          f"--user-data-dir={os.path.join(APP_DIR, '_webview', 'edge')}"])
    else:
        webbrowser.open(url)

    def watchdog():
        while True:
            time.sleep(5)
            idle = time.time() - last_seen["t"]
            if (last_seen["connected"] and idle > 20) or (not last_seen["connected"] and idle > 180):
                print("Окно закрыто, выхожу")
                if api._jobs.running:
                    api.cancel()
                    time.sleep(2)
                os._exit(0)

    threading.Thread(target=watchdog, daemon=True).start()
    server.serve_forever()


def _fatal(msg):
    print(msg)
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg[-1500:], "AniBaza TikTok Studio", 0x10)
        except Exception:
            pass


def main():
    api = Api()
    if webview is None or "--browser" in sys.argv:
        run_browser_mode(api)
        return
    window = webview.create_window(
        "AniBaza TikTok Studio", url=os.path.join(APP_DIR, "ui", "index.html"), js_api=api,
        width=1380, height=880, min_size=(1120, 720), background_color="#0b0b10")
    api._window = window
    webview.start(_bind_drop, (window, api), http_server=True, private_mode=False,
                  storage_path=os.path.join(APP_DIR, "_webview"))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _fatal("Не удалось запустить программу:\n\n" + traceback.format_exc() + "\nПодробности в app.log")
        if webview is not None and "--browser" not in sys.argv:
            # the native window failed (e.g. no WebView2) -> try the browser window
            try:
                run_browser_mode(Api())
            except Exception:
                traceback.print_exc()
