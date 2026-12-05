"""Picks the best short-video moments of an episode.

How it works (each step fixes a reason the old version picked bad moments):

1. Whisper words are cleaned: typical Whisper junk ("Субтитры сделал…", "Продолжение следует…",
   endless repeats) is dropped, and lines that look like song lyrics (opening/ending: low
   confidence, long sung vowels) are marked as music, so they are never chosen.
2. The words are split into numbered LINES (sentence ends and pauses). The model never writes
   timestamps and never re-quotes the text: it answers with line numbers, so every clip starts and
   ends on a whole phrase and the (slow) answer stays short.
3. The episode is read in overlapping blocks (at most MAX_BLOCK_SEC = 8 minutes, and never more than
   about 65% of the model's context window num_ctx, so 8k gives ~6-minute blocks). A 22-minute episode is
   3-4 calls: every call is short, shows its progress and one bad answer costs only one block. For every block the model returns the best moments (about one per two minutes) with a 1-10
   score, the key line (the punchline), a short title and a very short reason. Loud lines, long
   pauses and songs are marked in the text the model reads.
4. Every candidate is fitted to the wanted length around its key line (build-up before it, a
   short reaction after it) and gets bonus points for loud/emotional sound (shouting, music
   peaks from the dub track) and for lively dialogue.
5. The same moment found in two overlapping blocks is kept once (the higher score wins). The best
   candidates go to the model once more, side by side, to rank them against each other
   (block scores are not comparable between blocks).
6. The final clips never overlap and are spread over the episode: one per scene first, a second
   one from the same scene only when it is strong.
7. Final cut points snap to a pause, and to a scene cut right next to it when there is one,
   so a clip never starts or ends in the middle of a word or a shot.

The model is a local Ollama one (default: Qwen 27B, `qwen-uncensored`; if the chosen model is not
installed, the best installed one is used and the log says so). It stays loaded while one
episode is analysed and is unloaded right after, so Whisper and FFmpeg get the video memory back.
Failures (Ollama is off, no such model, out of memory, broken answers) raise AnalysisError with a
Russian text for the user; an empty result means the AI honestly found nothing.

A JSON report of all candidates and model calls is written next to the app (_tmp/analysis_*.json)
so a bad pick can be explained afterwards.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from typing import Callable, List, Optional

import httpx

try:
    import nowindow  # noqa: F401  (hide ffmpeg console windows on Windows)
except Exception:  # pragma: no cover
    pass

OLLAMA_BASE = "http://localhost:11434"
OLLAMA_URL = OLLAMA_BASE + "/api/generate"
OLLAMA_TAGS_URL = OLLAMA_BASE + "/api/tags"
OLLAMA_PS_PATH = "/api/ps"

DEFAULT_MODEL = "qwen-uncensored"   # the team's local Qwen 27B (Q4_K_M, 17 GB)
LEGACY_MODEL = "llama3.1"           # the default of older versions, still in old settings.json files
PUBLIC_MODEL = "qwen3.5:27b"        # the same size of Qwen from the Ollama library, for everyone else in the team
# what to use when the chosen model is not installed: best first (then any other qwen, llama3.1, anything)
MODEL_PREFERENCE = (DEFAULT_MODEL, PUBLIC_MODEL, "qwen2.5:14b")
DEFAULT_NUM_CTX = 16384
NUM_CTX_CHOICES = (8192, 16384, 32768)
KEEP_ALIVE = "30m"                  # keep the model in memory between the calls of one analysis
# One request is watched by three timers (seconds): the model load and the reading of the prompt emit nothing,
# then the answer streams in; a silent pause in the middle of it means the model is stuck.
FIRST_CHUNK_TIMEOUT = 900.0         # until the first piece of the answer: load the model + read the prompt
STALL_TIMEOUT = 180.0               # silence between two pieces of the answer
TOTAL_TIMEOUT = 1800.0              # the whole request
WATCH_POLL = 0.2                    # how often the waiting thread looks at the timers and the cancel button
TOKENS_EVERY = 1.0                  # on_tokens is called about once per second
OLLAMA_PS_TIMEOUT = 3.0

CHARS_PER_TOKEN = 2.5               # conservative for Russian text
TRANSCRIPT_SHARE = 0.65             # part of the context one request fills: instructions + a block of transcript +
                                    # room for the answer (the rest is a safety margin: tokens are only estimated)
MAX_BLOCK_SEC = 480.0               # 8 minutes: short calls with visible progress, whatever the context is
BLOCK_OVERLAP_MIN, BLOCK_OVERLAP_MAX = 60.0, 120.0
MAX_MOMENTS_PER_BLOCK = 12
TOKENS_PER_MOMENT = 130             # answer tokens one moment needs (numbers, category, reason, score, title)

# What the AI director may look for (ids are stored in settings, labels are shown in the app)
CATEGORIES = {
    "hype": ("Хайп и пафос", "хайп и пафос: герой показывает силу, дерзит противнику, бросает вызов, угрожает, произносит речь о решимости, кричит на эмоциях"),
    "funny": ("Угар", "угар: по-настоящему смешные, абсурдные или очень неловкие сцены и перепалки"),
    "villain": ("Монологи злодеев", "монологи злодеев: холодные, расчётливые или безумные речи о власти, боли и устройстве мира"),
    "twist": ("Твисты", "твисты: предательство, шокирующее раскрытие тайны, резкий поворот сюжета"),
    "drama": ("Драма", "драма: душераздирающие и грустные сцены, потеря, признание, слёзы"),
    "romance": ("Романтика", "романтика: милые, романтичные или флиртующие сцены между героями"),
}
DEFAULT_CATEGORIES = ["hype", "funny", "villain", "twist"]

# ---------------------------------------------------------------- 1. clean the transcript

_JUNK = re.compile(
    r"субтитр|редактор|корректор|продолжение следует|спасибо за (?:просмотр|внимание)|подпис(?:ывайтесь|ка)"
    r"|ставьте лайк|dimatorzok|amara|перевод(?:чик)?:|озвуч(?:ка|ено|ил)|колокольчик|до новых встреч"
    r"|смотрите (?:в|на) следующ|в следующей серии|www\.|\.com|\.ru\b",
    re.I)
SENT_END = (".", "!", "?", "…")


def clean_words(words_data: List[dict]) -> List[dict]:
    """Drops Whisper hallucinations; the rest of the app (subtitles) can use the result too."""
    words = [dict(w) for w in words_data if str(w.get("word", "")).strip()]
    if not words:
        return []
    out, buf = [], []

    def flush():
        text = "".join(w["word"] for w in buf).strip()
        if buf and not _JUNK.search(text):
            out.extend(buf)
        buf.clear()

    for i, w in enumerate(words):
        buf.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        if w["word"].strip().endswith(SENT_END) or nxt is None or nxt["start"] - w["end"] > 1.0:
            flush()
    flush()

    # The same short phrase over and over (Whisper loop) -> keep only the first three
    res, seen = [], {}
    for line in _split_lines(out):
        key = re.sub(r"[^\wа-яё]+", "", line["text"].lower())
        if len(key) < 25:
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 3 and _recent_repeat(res, key):
                continue
        res.extend(out[line["w0"]:line["w1"] + 1])
    return res


def _recent_repeat(words: List[dict], key: str) -> bool:
    tail = re.sub(r"[^\wа-яё]+", "", "".join(w["word"] for w in words[-40:]).lower())
    return tail.count(key) >= 3


def _split_lines(words: List[dict], max_len: float = 12.0, max_words: int = 28) -> List[dict]:
    """Groups words into lines: a sentence end, a pause > 0.7 s, or a too-long run ends a line."""
    lines, w0 = [], 0
    for i, w in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else None
        txt = w["word"].strip()
        too_long = (w["end"] - words[w0]["start"] > max_len and txt.endswith((",", ";", ":", "—"))) \
            or (i - w0 + 1) >= max_words
        if nxt is None or txt.endswith(SENT_END) or nxt["start"] - w["end"] > 0.7 or too_long:
            seg = words[w0:i + 1]
            probs = [float(x.get("probability", 1.0) or 0) for x in seg]
            durs = sorted(x["end"] - x["start"] for x in seg)
            lines.append({
                "w0": w0, "w1": i,
                "start": float(seg[0]["start"]), "end": float(seg[-1]["end"]),
                "text": "".join(x["word"] for x in seg).strip(),
                "prob": sum(probs) / len(probs),
                "med_word": durs[len(durs) // 2],
                "gap_before": float(seg[0]["start"] - words[w0 - 1]["end"]) if w0 else 99.0,
                "gap_after": float(nxt["start"] - w["end"]) if nxt else 99.0,
            })
            w0 = i + 1
    for idx, ln in enumerate(lines):
        ln["i"] = idx
        n = max(1, ln["w1"] - ln["w0"] + 1)
        # sung lyrics: Whisper is unsure and words are stretched
        ln["music"] = (ln["prob"] < 0.45) or (ln["med_word"] > 0.85 and n >= 3) or \
            (ln["prob"] < 0.6 and ln["med_word"] > 0.55)
    _mark_song_blocks(lines)
    return lines


def _mark_song_blocks(lines: List[dict]):
    """An opening/ending is a ~1.5 min run of music-like lines: mark the whole run, holes included."""
    n = len(lines)
    for i in range(n):
        if not lines[i]["music"]:
            continue
        j, music, total = i, 0, 0
        while j < n and lines[j]["start"] - lines[i]["start"] < 90:
            total += 1
            music += lines[j]["music"]
            j += 1
        if total >= 6 and music / total >= 0.5:
            for k in range(i, j):
                if lines[k]["music"] or (lines[k]["prob"] < 0.7):
                    lines[k]["music"] = True


# ---------------------------------------------------------------- audio: loudness curve

def loudness_curve(video_path: str, hop: float = 0.5) -> Optional[List[float]]:
    """RMS loudness in dB per `hop` seconds of the episode's audio (None if ffmpeg/numpy fail)."""
    try:
        import numpy as np
        sr = 8000
        proc = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", video_path, "-vn", "-ac", "1", "-ar", str(sr),
             "-f", "s16le", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        a = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
        step = int(sr * hop)
        if len(a) < step * 10:
            return None
        a = a[: len(a) // step * step].reshape(-1, step)
        rms = np.sqrt((a ** 2).mean(axis=1) + 1e-10)
        return (20 * np.log10(rms)).tolist()
    except Exception as e:
        print(f"Loudness analysis skipped: {e}")
        return None


def _audio_bonus(curve: Optional[List[float]], start: float, end: float, ref: float, hop: float = 0.5) -> float:
    """0..2: how much louder than the episode's typical speech the loudest part of the moment is."""
    if not curve:
        return 0.0
    seg = curve[int(start / hop): max(int(start / hop) + 1, int(end / hop))]
    if not seg:
        return 0.0
    top = sorted(seg, reverse=True)[: max(1, len(seg) // 6)]
    peak = sum(top) / len(top)
    return max(0.0, min(2.0, (peak - ref) / 4.0))


def _speech_ref(curve: Optional[List[float]], lines: List[dict], hop: float = 0.5) -> float:
    if not curve:
        return 0.0
    vals = []
    for ln in lines:
        if not ln["music"]:
            vals.extend(curve[int(ln["start"] / hop): int(ln["end"] / hop) + 1])
    vals = sorted(vals or curve)
    return vals[int(len(vals) * 0.75)]  # loud-ish normal speech


# ---------------------------------------------------------------- LLM (Ollama)

class AnalysisError(RuntimeError):
    """The AI could not do its job (Ollama is off, no model, no memory...). The text is Russian, for the user."""


class BadAnswer(AnalysisError):
    """The model answered, but not with usable JSON (even after a retry)."""


class Stalled(AnalysisError):
    """One request hung or broke off (a timer fired, the connection was lost). Other parts may still work;
    «Ollama is off», «no such model» and «out of memory» are plain AnalysisError and stop the analysis at once."""


class NeverStarted(Stalled):
    """The model did not produce a single piece within FIRST_CHUNK_TIMEOUT. If no part has worked yet, the next
    parts would hang the same way, so the analysis stops instead of waiting that long for every part."""


_MSG_NOT_RUNNING = ("Ollama не запущена: не могу подключиться к localhost:11434. "
                    "Открой программу Ollama (значок в трее) и запусти нарезку ещё раз.")


def normalize_num_ctx(value) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_NUM_CTX
    return value if value in NUM_CTX_CHOICES else DEFAULT_NUM_CTX


def num_threads() -> int:
    """Physical-ish cores (os.cpu_count() counts hyper-threads), at most 8."""
    return max(2, min(8, (os.cpu_count() or 8) // 2))


def _est_tokens(text: str) -> int:
    """Conservative size of Russian text in tokens (~1 token per 2.5 characters)."""
    return int(len(text) / CHARS_PER_TOKEN) + 1


def _has_model(name: str, installed: List[str]) -> bool:
    base = name.removesuffix(":latest")
    return any(m.removesuffix(":latest") == base for m in installed)


def installed_models() -> List[str]:
    """Names of the models Ollama has (one cheap GET). Raises AnalysisError if Ollama is not running."""
    try:
        r = httpx.get(OLLAMA_TAGS_URL, timeout=httpx.Timeout(10.0, connect=3.0))
        r.raise_for_status()
        return [str(m.get("name", "")) for m in r.json().get("models", [])]
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise AnalysisError(_MSG_NOT_RUNNING) from None
    except Exception as e:
        raise AnalysisError(f"Ollama не отвечает на запрос списка моделей ({e}). Перезапусти Ollama.") from None


def migrate_default_model(current: str, installed: List[str]) -> str:
    """Old settings say llama3.1 (the previous default): move them to the best installed Qwen (same preference
    order as resolve_model: qwen-uncensored, qwen3.5:27b, qwen2.5:14b, any other Qwen); no Qwen: keep `current`."""
    if (current or "").removesuffix(":latest") == LEGACY_MODEL:
        best = best_installed_model(installed)
        if best and "qwen" in best.lower():
            return best
    return current


def best_installed_model(installed: List[str]) -> Optional[str]:
    """The best model Ollama has for picking moments: qwen-uncensored, the public Qwen 27B, qwen2.5:14b,
    any other Qwen, llama3.1, then whatever is there (None if there is nothing)."""
    names = [m.removesuffix(":latest") for m in installed if m and "embed" not in m.lower()]
    for want in MODEL_PREFERENCE:
        if want in names:
            return want
    qwen = sorted(m for m in names if "qwen" in m.lower())
    if qwen:
        return next((m for m in qwen if "27b" in m.lower()), qwen[0])
    if LEGACY_MODEL in names:
        return LEGACY_MODEL
    return names[0] if names else None


def effective_model(name: str, installed: List[str]) -> Optional[str]:
    """What resolve_model would pick, without printing or raising: None when Ollama has no model at all."""
    name = (name or DEFAULT_MODEL).strip()
    if _has_model(name, installed):
        return name
    return best_installed_model(installed)


def resolve_model(name: str, installed: List[str]) -> str:
    """The model to really use: `name` if it is installed, otherwise the best installed one (the log says
    which). An error only when Ollama has no model at all."""
    name = (name or DEFAULT_MODEL).strip()
    if _has_model(name, installed):
        return name
    best = best_installed_model(installed)
    if best is None:
        raise AnalysisError(
            f"В Ollama нет ни одной нейросети (выбрана «{name}»). Скачай модель в командной строке: "
            f"ollama pull {PUBLIC_MODEL} (17 ГБ, нужна видеокарта 12 ГБ и 32 ГБ памяти) "
            f"или лёгкую: ollama pull {LEGACY_MODEL}. Потом запусти нарезку ещё раз.")
    print(f"Модель {name} не найдена в Ollama, использую {best}.")
    return best


def _ollama_error(status: int, text: str, model: str, num_ctx: int) -> AnalysisError:
    low = text.lower()
    if status == 404 or "not found" in low:
        return AnalysisError(
            f"Нейросеть «{model}» не установлена в Ollama. Установи её (ollama pull {model}) "
            f"или выбери другую модель в «Новой нарезке». Ответ Ollama: {text[:200]}")
    if any(k in low for k in ("memory", "cuda", "alloc", "vram", "runner process", "killed")):
        return AnalysisError(
            f"Ollama не хватило памяти для «{model}» (контекст {num_ctx}). Закрой игры и тяжёлые программы "
            f"или уменьши «Память нейросети (контекст)» в Настройках. Ответ Ollama: {text[:300]}")
    return AnalysisError(f"Ollama вернула ошибку для «{model}» (код {status}): {text[:300] or 'без текста'}")


def _error_text(r: httpx.Response) -> str:
    try:
        return str(r.json().get("error") or "").strip() or r.text.strip()
    except Exception:
        return r.text.strip()


class _Cancelled(Exception):
    """Used only when video_editor (and its Cancelled) cannot be imported, e.g. in tests."""


def _cancelled() -> Exception:
    try:
        from video_editor import Cancelled
        return Cancelled()
    except ImportError:
        return _Cancelled()


def _minutes(seconds: float) -> str:
    return f"{max(1, round(seconds / 60))}"


def _post(body: dict, cancel=None, on_tokens: Callable[[int], None] | None = None, mem: dict | None = None) -> dict:
    """One streaming request to Ollama (NDJSON lines). Returns {"status", "err_text", "stream_error", "response",
    "final", "first_seconds"}: the text of the answer, and the last (`done: true`) line with the token counts.

    The request always runs in a helper thread and this thread watches it: the «Отменить» button (the connection is
    closed, Ollama stops generating, Cancelled is raised at once) and three timers: nothing at all for
    FIRST_CHUNK_TIMEOUT (the model is not loading / the prompt does not fit the memory), silence for STALL_TIMEOUT
    in the middle of the answer, TOTAL_TIMEOUT for everything. A timer raises AnalysisError and says which phase
    stalled. `on_tokens(n)` gets the number of pieces received so far, about once per TOKENS_EVERY seconds.
    `mem` (a dict {"info", "logged"}) makes the first received piece, and any timer failure, look at /api/ps: the
    share of the model on the video card goes to the log once and into the text of the failure."""
    model = body.get("model")
    # connect fast (is Ollama there at all?); the real limits are the timers below, this read timeout is a last resort
    client = httpx.Client(timeout=httpx.Timeout(TOTAL_TIMEOUT + 60.0, connect=5.0))
    st = {"status": None, "err_text": "", "stream_error": None, "parts": [], "final": None,
          "lines": 0, "tokens": 0, "last": None, "first": None}
    box = {}

    def work():
        try:
            with client.stream("POST", OLLAMA_URL, json=body) as r:
                st["status"] = r.status_code
                if r.status_code >= 400:  # the status comes before the body: the 400 fallbacks need only this
                    r.read()
                    st["err_text"] = _error_text(r)
                    return
                for line in r.iter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    now = time.monotonic()
                    st["last"] = now
                    if st["first"] is None:
                        st["first"] = now
                    st["lines"] += 1
                    if obj.get("error"):
                        st["stream_error"] = str(obj["error"])
                        return
                    piece = obj.get("response") or ""
                    if piece or obj.get("thinking"):
                        st["tokens"] += 1
                    if piece:
                        st["parts"].append(piece)
                    if obj.get("done"):
                        st["final"] = obj
                        return
        except BaseException as e:
            box["e"] = e

    def close():
        try:
            client.close()
        except Exception:
            pass

    dropped = []

    def drop():
        if not dropped:  # once is enough
            dropped.append(True)
            threading.Thread(target=close, daemon=True).start()  # never wait for a stuck socket

    def probe() -> str:
        """Looks at /api/ps (once), logs the line once; returns the note to add to an error text."""
        if mem is None:
            return ""
        if mem.get("info") is None and not mem.get("logged"):
            mem["info"] = ollama_memory(model) or None
            if mem["info"]:
                mem["logged"] = True
                print(memory_note(mem["info"]))
        return " " + memory_note(mem["info"]) if mem.get("info") else ""

    th = threading.Thread(target=work, daemon=True)
    t0 = time.monotonic()
    sent, last_cb, probed = 0, 0.0, False
    th.start()
    try:
        while True:
            th.join(WATCH_POLL)
            now = time.monotonic()
            if on_tokens and st["tokens"] != sent and now - last_cb >= TOKENS_EVERY:
                sent, last_cb = st["tokens"], now
                on_tokens(sent)
            if not th.is_alive():
                break
            if st["lines"] and not probed:
                probed = True
                probe()
            if cancel is not None and cancel.is_set():
                drop()
                raise _cancelled()
            hint = ("уменьши «Память нейросети (контекст)» в Настройках или выбери модель полегче.")
            if st["lines"] == 0 and now - t0 > FIRST_CHUNK_TIMEOUT:
                drop()
                raise NeverStarted(
                    f"Нейросеть «{model}» не начала отвечать за {_minutes(FIRST_CHUNK_TIMEOUT)} мин — скорее всего "
                    f"не хватает видеопамяти (модель грузится или читает текст на процессоре): {hint}" + probe())
            if st["lines"] and now - st["last"] > STALL_TIMEOUT:
                drop()
                raise Stalled(
                    f"Нейросеть «{model}» замолчала посреди ответа: новых слов нет уже {_minutes(STALL_TIMEOUT)} мин. "
                    f"Скорее всего, ей не хватает памяти: {hint}" + probe())
            if now - t0 > TOTAL_TIMEOUT:
                drop()
                raise Stalled(
                    f"Нейросеть «{model}» не закончила ответ за {_minutes(TOTAL_TIMEOUT)} мин. Скорее всего, она "
                    f"слишком медленная для этой памяти: {hint}" + probe())
        if on_tokens and st["tokens"] != sent:
            on_tokens(st["tokens"])
    finally:
        if th.is_alive():
            drop()
        else:
            close()
    if "e" in box:
        try:
            raise box["e"]
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise AnalysisError(_MSG_NOT_RUNNING) from None
        except httpx.TimeoutException:
            raise Stalled(
                f"Нейросеть «{model}» перестала отвечать (обрыв по таймауту). Скорее всего, ей не хватает памяти: "
                "уменьши «Память нейросети (контекст)» в Настройках или выбери модель полегче.") from None
        except httpx.HTTPError as e:
            raise Stalled(f"Связь с Ollama оборвалась ({e}). Проверь, что Ollama работает, и запусти ещё раз.") from None
    return {"status": st["status"], "err_text": st["err_text"], "stream_error": st["stream_error"],
            "response": "".join(st["parts"]), "final": st["final"],
            "first_seconds": round(st["first"] - t0, 1) if st["first"] else None}


def _parse_json(text: str):
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    text = re.sub(r"^```(?:json)?|```$", "", text).strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        a, z = text.find("{"), text.rfind("}")
        if 0 <= a < z:
            try:
                return json.loads(text[a:z + 1])
            except ValueError:
                pass
    return None


def _ask(model: str, prompt: str, schema: dict, num_predict: int = 700, num_ctx: int = DEFAULT_NUM_CTX,
         calls: list | None = None, cancel=None, on_tokens: Callable[[int], None] | None = None,
         mem: dict | None = None) -> dict:
    """One Ollama call that returns parsed JSON. Raises AnalysisError (Russian text) when Ollama fails and
    BadAnswer when the answer is not JSON twice in a row. `on_tokens(n)` reports the answer as it streams in."""
    body = {
        "model": model, "prompt": prompt, "stream": True,
        "think": False,            # thinking tokens are slow and are not part of the JSON answer
        "format": schema,
        "keep_alive": KEEP_ALIVE,  # stay loaded between the parts of one episode
        "options": {"num_ctx": int(num_ctx), "num_thread": num_threads(), "temperature": 0.2,
                    "num_predict": int(num_predict)},  # num_gpu is not set: Ollama offloads layers itself
    }
    problem = ""
    for attempt in range(2):
        t0 = time.time()
        r = _post(body, cancel, on_tokens, mem)
        for _ in range(2):  # older Ollama / other models: no `think`, no JSON-schema `format`
            if r["status"] != 400:
                break
            err = r["err_text"].lower()
            if "think" in err and "think" in body:
                del body["think"]
            elif body["format"] != "json" and not any(k in err for k in ("memory", "not found", "cuda")):
                body["format"] = "json"
            else:
                break
            r = _post(body, cancel, on_tokens, mem)
        if r["status"] is not None and r["status"] >= 400:
            raise _ollama_error(r["status"], r["err_text"], model, int(num_ctx))
        if r["stream_error"]:
            raise _ollama_error(500, r["stream_error"], model, int(num_ctx))
        data = r["final"]
        if data is None:
            raise Stalled("Связь с Ollama оборвалась посреди ответа. Проверь, что Ollama работает "
                                "(не закрылась ли она из-за нехватки памяти), и запусти ещё раз.")
        if calls is not None:
            calls.append({"seconds": round(time.time() - t0, 1), "first_chunk_seconds": r["first_seconds"],
                          "prompt_tokens": data.get("prompt_eval_count"),
                          "answer_tokens": data.get("eval_count"), "done_reason": data.get("done_reason"),
                          "num_predict": body["options"]["num_predict"]})
        used = data.get("prompt_eval_count") or 0
        if used and used + body["options"]["num_predict"] >= int(num_ctx):
            print(f"Внимание: запрос занял {used} токенов из {num_ctx}, текст мог не поместиться в память нейросети.")
        res = _parse_json(r["response"])
        if isinstance(res, dict):
            return res
        if data.get("done_reason") == "length":
            problem = "ответ не поместился и оборвался"
            body["options"]["num_predict"] = int(body["options"]["num_predict"] * 2)
        else:
            problem = "ответ не в формате JSON"
        print(f"Нейросеть ответила неправильно ({problem}), попытка {attempt + 1} из 2.")
    raise BadAnswer(f"Нейросеть «{model}» дважды ответила не в формате JSON ({problem}). "
                    "Попробуй ещё раз или выбери другую модель.")


def ollama_memory(model: str) -> Optional[dict]:
    """How much of the loaded model sits on the video card (GET /api/ps; None on any error or if the model is not
    listed): {"size_gb", "vram_gb", "gpu_percent"}."""
    try:
        r = httpx.get(OLLAMA_BASE + OLLAMA_PS_PATH, timeout=OLLAMA_PS_TIMEOUT)
        r.raise_for_status()
        want = model.removesuffix(":latest")
        for m in r.json().get("models", []):
            if want in (str(m.get("name", "")).removesuffix(":latest"), str(m.get("model", "")).removesuffix(":latest")):
                size, vram = float(m["size"]), float(m.get("size_vram") or 0)
                if size <= 0:
                    return None
                return {"size_gb": round(size / 1024 ** 3, 1), "vram_gb": round(vram / 1024 ** 3, 1),
                        "gpu_percent": int(round(100 * min(vram, size) / size))}
    except Exception:
        pass
    return None


def memory_note(mem: dict) -> str:
    """The log line about the model's place in memory (and what to do if part of it is on the processor)."""
    text = f"Нейросеть в памяти: {mem['size_gb']:.1f} ГБ, на видеокарте {mem['gpu_percent']}%"
    if mem["gpu_percent"] < 100:
        text += (" — часть на процессоре, будет медленнее. Попробуй уменьшить «Память нейросети (контекст)» "
                 "в Настройках или выбрать модель полегче.")
    return text


def unload_model(model: str, timeout: float = 60.0) -> bool:
    """Asks Ollama to free the model's memory now (Whisper and FFmpeg need the video card next)."""
    try:
        httpx.post(OLLAMA_URL, json={"model": model, "prompt": "", "keep_alive": 0, "stream": False},
                   timeout=httpx.Timeout(timeout, connect=3.0))
        return True
    except Exception as e:
        print(f"Не получилось выгрузить нейросеть из памяти: {e}")
        return False


def _block_schema(cats: List[str]) -> dict:
    # property order = answer order: the short reason comes before the score, so the score is thought through
    return {
        "type": "object",
        "properties": {"moments": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "key_line": {"type": "integer"}, "first_line": {"type": "integer"}, "last_line": {"type": "integer"},
                "category": {"type": "string", "enum": list(cats)},
                "why": {"type": "string"}, "score": {"type": "integer"}, "title": {"type": "string"},
            },
            "required": ["key_line", "first_line", "last_line", "category", "why", "score", "title"]}}},
        "required": ["moments"],
    }


_RANK_SCHEMA = {
    "type": "object",
    "properties": {"ranking": {"type": "array", "items": {"type": "integer"}}},
    "required": ["ranking"],
}


def _fmt_t(t: float) -> str:
    return f"{int(t // 60)}:{int(t % 60):02d}"


def _render_lines(block: List[dict]) -> str:
    """Transcript lines as the model sees them. Songs and long pauses become one marker line (a scene border)."""
    out, in_song = [], False
    for ln in block:
        if ln["music"]:
            if not in_song:
                out.append("— песня —")
            in_song = True
            continue
        if not in_song and out and ln["gap_before"] >= 4.0:
            out.append(f"— пауза {ln['gap_before']:.0f} с —")
        in_song = False
        out.append(f"[{ln['i']}] {_fmt_t(ln['start'])} {ln['text']}" + (" (громко)" if ln.get("loud") else ""))
    return "\n".join(out)


def _block_quota(seconds: float) -> int:
    """How many moments one block may return: about one per two minutes."""
    return max(2, min(MAX_MOMENTS_PER_BLOCK, int(round(seconds / 120.0))))


def _block_predict(quota: int) -> int:
    """Answer size limit: one moment is 3 numbers, a category, <=10 words, a score and a <=60 char title."""
    return 90 + TOKENS_PER_MOMENT * quota


def _block_prompt(block: List[dict], cats: List[str], min_len: float, max_len: float, quota: int = 2) -> str:
    wanted = "\n".join(f"- {c}: {CATEGORIES[c][1]}" for c in cats)
    return f"""Ты монтажёр TikTok-канала аниме в русской озвучке. Ты режешь серии на вертикальные клипы по {min_len:.0f}–{max_len:.0f} секунд, которые досматривают до конца и пересылают друзьям.

Ниже часть расшифровки серии (русский дубляж; текст распознан автоматически, поэтому слова и имена бывают искажены). Формат строки: [номер] минута:секунда текст. Пометка (громко) значит, что здесь крик, удар или пик музыки. Строки «— пауза —» и «— песня —» означают границу сцены.

Задача: выбери до {quota} лучших моментов из РАЗНЫХ сцен. Лучше меньше, но сильных. Если сильных моментов нет, верни пустой список.

Сильный клип:
1. Цепляет с первых 2 секунд: первая реплика сразу интригует (вызов, крик, странная или дерзкая фраза, острый вопрос), а не «привет», «итак» или «кстати».
2. Имеет развязку: ключевую реплику (панчлайн, угрозу, признание, неожиданный поворот, срыв), ради которой клип досмотрят.
3. Понятен без серии: человек, который не видел это аниме, поймёт, что происходит и почему это смешно, страшно или круто.
4. Закончен: не начинается с ответа на вопрос, которого не слышно, и не обрывается посреди разговора.

Какие моменты нужны:
{wanted}

Не подходят (оценка 1–4): объяснение правил мира и планов, инструктаж, пересказ прошлых событий, приветствия и бытовая болтовня, длинный спокойный монолог, реплики, понятные только тем, кто смотрел раньше.

Оценка score от 1 до 10, строго: 9–10 перешлют друзьям; 7–8 сильный момент; 5–6 обычный диалог; 1–4 скучно. Большая часть серии тянет на 3–6, не завышай. Моменты слабее 6 не возвращай.

Для каждого момента укажи НОМЕРА строк из расшифровки:
- key_line: ключевая реплика (развязка);
- first_line: строка-крючок, с которой начать клип: начало реплики или обмена репликами за несколько строк до key_line, не середина ответа;
- last_line: key_line или 1–3 строки после неё (реакция). От first_line до last_line по времени должно быть примерно {min_len:.0f}–{max_len:.0f} секунд;
- category: одно из {", ".join(cats)};
- why: не больше 10 слов, в чём крючок и развязка;
- score: оценка;
- title: заголовок-крючок на русском, не длиннее 60 символов, без кавычек, хэштегов и эмодзи, не выдаёт развязку.

Текст расшифровки не переписывай и не цитируй. Ответ: только JSON.

Расшифровка:
{_render_lines(block)}
"""


def _rank_predict(n: int) -> int:
    return 40 + 8 * n


def _rank_prompt(cands: List[dict], lines: List[dict], num_ctx: int = DEFAULT_NUM_CTX) -> str:
    """Candidates side by side, in the given order and without their block scores, so no order is suggested."""
    room = (num_ctx - 700 - _rank_predict(len(cands))) * 0.5 * CHARS_PER_TOKEN
    per = int(max(250, min(1500, room / max(1, len(cands)))))
    parts = []
    for k, c in enumerate(cands):
        seg = [ln for ln in lines[c["l0"]:c["l1"] + 1] if not ln["music"]]
        text = " / ".join(("➤ " if ln["i"] == c["key"] else "") + ln["text"] for ln in seg)
        if len(text) > per:  # keep the start (the hook) and the part around the key line
            head = text[: per // 3]
            rest = per - len(head)
            pos = max(0, text.find("➤"))
            a = max(len(head), min(pos - rest // 2, len(text) - rest))
            text = head + " … " + text[a:a + rest]
        parts.append(f"#{k} ({c['category']}, {c['end'] - c['start']:.0f} с, с {_fmt_t(c['start'])}): {text}")
    joined = "\n\n".join(parts)
    return f"""Ты монтажёр TikTok-канала аниме в русской озвучке. Ниже кандидаты в клипы из одной серии: реплики идут через « / », значок ➤ стоит перед ключевой репликой.

Расставь ВСЕХ кандидатов от самого сильного к самому слабому. Сравнивай их между собой честно, по одним правилам:
- цепляет ли начало в первые 2 секунды;
- есть ли сильная развязка (панчлайн, поворот, угроза, признание, срыв);
- понятно ли без просмотра серии;
- эмоция, юмор или пафос сильнее, чем у остальных.
Скучные, спокойные и непонятные без контекста ставь в конец. Если два кандидата из одной и той же сцены, высоко ставь только лучший из них.

Ответ: только JSON вида {{"ranking": [номера кандидатов по порядку]}}, каждый номер один раз, без пояснений.

Кандидаты:
{joined}
"""


# ---------------------------------------------------------------- blocks sized to the model's context

def plan_blocks(lines: List[dict], num_ctx: int, cats: List[str] | None = None,
                min_len: float = 25, max_len: float = 60) -> List[List[dict]]:
    """Overlapping pieces of the episode: at most MAX_BLOCK_SEC (8 minutes) and at most what the context allows.

    One request (instructions + block + room for the answer) fills about TRANSCRIPT_SHARE (65%) of the
    window; the rest is a safety margin, because the token count is only an estimate. Only a small num_ctx
    (8k) makes blocks shorter than the 8-minute cap; a big one just leaves memory unused. Short calls show
    their progress and one bad answer costs one block. Neighbours overlap, so a moment on a border is whole
    in one of them."""
    cats = cats or DEFAULT_CATEGORIES
    if not lines:
        return []
    overhead = _est_tokens(_block_prompt([], cats, min_len, max_len, MAX_MOMENTS_PER_BLOCK))
    limit = num_ctx * TRANSCRIPT_SHARE  # the whole request: instructions + transcript + room for the answer
    blocks, i, n = [], 0, len(lines)
    while i < n:
        j, used = i, 0
        while j < n:
            ln = lines[j]
            cost = 0 if ln["music"] else _est_tokens(f"[{ln['i']}] {_fmt_t(ln['start'])} {ln['text']}\n")
            seconds = ln["end"] - lines[i]["start"]
            answer = _block_predict(_block_quota(seconds))
            if j > i and j - i >= 8 and (overhead + used + cost + answer > limit or seconds > MAX_BLOCK_SEC):
                break
            used += cost
            j += 1
        blk = lines[i:j]
        if sum(1 for ln in blk if not ln["music"]) >= 4:
            blocks.append(blk)
        if j >= n:
            break
        span = blk[-1]["end"] - blk[0]["start"]
        # the overlap is 1-2 minutes, but never more than 40% of the block (tiny blocks must still move on)
        back_to = blk[-1]["end"] - min(span * 0.4, max(BLOCK_OVERLAP_MIN, min(BLOCK_OVERLAP_MAX, span * 0.2)))
        i = max(i + 1, next((k for k in range(i + 1, j) if lines[k]["start"] >= back_to), j))
    return blocks


# ---------------------------------------------------------------- candidates: dedupe and final choice

def dedupe_candidates(cands: List[dict]) -> List[dict]:
    """The same moment found in two overlapping blocks (or twice in one) is kept once, with the higher score.
    Being found twice independently (by two different blocks) is a good sign: the survivor gets a small bonus."""
    uniq = []
    for c in sorted(cands, key=lambda c: -c["total"]):
        twin = None
        for u in uniq:
            over = min(c["end"], u["end"]) - max(c["start"], u["start"])
            shorter = min(c["end"] - c["start"], u["end"] - u["start"])
            same_key = u["l0"] <= c["key"] <= u["l1"] and c["l0"] <= u["key"] <= c["l1"]
            if over >= 0.3 * shorter or same_key:
                twin = u
                break
        if twin is None:
            uniq.append(c)
        elif not twin.get("agree") and c.get("block") != twin.get("block"):  # two answers of one block do not count
            twin["agree"] = 1
            twin["total"] = round(twin["total"] + 0.5, 2)
    return uniq


def select_clips(pool: List[dict], max_clips: int, scene_gap: float = 120.0) -> List[dict]:
    """The final clips: best first, never overlapping, and spread over the episode.

    Pass 1 takes at most one clip per scene (clips closer than `scene_gap` count as one scene) and slightly
    prefers a category that is not chosen yet. Pass 2 fills the free places with a second clip from a scene,
    but only a strong one (model score 7+), and never a third."""
    def mid(c):
        return (c["start"] + c["end"]) / 2

    def free(c, chosen):
        return all(c["end"] + 5 <= o["start"] or c["start"] >= o["end"] + 5 for o in chosen)

    chosen: List[dict] = []
    rest = sorted(pool, key=lambda c: -c["total"])
    while len(chosen) < max_clips:
        ok = [c for c in rest if free(c, chosen) and all(abs(mid(c) - mid(o)) >= scene_gap for o in chosen)]
        if not ok:
            break
        best = max(ok, key=lambda c: c["total"] - 0.4 * sum(1 for o in chosen if o["category"] == c["category"]))
        chosen.append(best)
        rest.remove(best)
    for c in rest:
        if len(chosen) >= max_clips:
            break
        if c["llm"] >= 7 and free(c, chosen) and sum(1 for o in chosen if abs(mid(c) - mid(o)) < scene_gap) < 2:
            chosen.append(c)
    return chosen


# ---------------------------------------------------------------- fitting a moment to the length

def _fit(lines: List[dict], l0: int, key: int, l1: int, min_len: float, max_len: float) -> tuple[int, int]:
    """Grows/shrinks the line range around the key line until the length is within [min_len, max_len]."""
    n = len(lines)
    l0, l1 = max(0, min(l0, key)), min(n - 1, max(l1, key))

    def dur(a, b):
        return lines[b]["end"] - lines[a]["start"]

    # too long: drop lines from the side farther from the key line (keep 1 reaction line after it)
    while dur(l0, l1) > max_len and l1 > l0:
        before = lines[key]["start"] - lines[l0]["start"]
        if l1 > key + 1 and (lines[l1]["end"] - lines[key]["end"]) > before * 0.5:
            l1 -= 1
        elif l0 < key:
            l0 += 1
        elif l1 > key:
            l1 -= 1
        else:
            break
    # too short: add build-up before (until the key line sits at ~2/3) and reaction after
    while dur(l0, l1) < min_len:
        before = lines[key]["start"] - lines[l0]["start"]
        can_back = l0 > 0 and not lines[l0 - 1]["music"] and dur(l0 - 1, l1) <= max_len
        can_fwd = l1 < n - 1 and not lines[l1 + 1]["music"] and dur(l0, l1 + 1) <= max_len
        want_back = before < 2 * (dur(l0, l1) - before) or not can_fwd
        if can_back and want_back:
            l0 -= 1
        elif can_fwd:
            l1 += 1
        elif can_back:
            l0 -= 1
        else:
            break
    # start on a new thought: if the line before is glued to ours (no pause, no sentence end), take it
    for _ in range(3):
        prev = lines[l0 - 1] if l0 > 0 else None
        if prev and not prev["music"] and lines[l0]["gap_before"] < 0.35 \
                and not prev["text"].endswith(SENT_END) and dur(l0 - 1, l1) <= max_len:
            l0 -= 1
        else:
            break
    # do not stop on a question that is answered right away
    if lines[l1]["text"].endswith("?") and l1 < n - 1 and lines[l1]["gap_after"] < 1.5 \
            and not lines[l1 + 1]["music"] and dur(l0, l1 + 1) <= max_len:
        l1 += 1
    return l0, l1


def _text_bonus(lines: List[dict], l0: int, l1: int) -> float:
    """0..1: lively dialogue (exclamations, questions, short lines back and forth)."""
    seg = lines[l0:l1 + 1]
    if not seg:
        return 0.0
    excl = sum(ln["text"].count("!") for ln in seg)
    q = sum(ln["text"].count("?") for ln in seg)
    span = max(1.0, seg[-1]["end"] - seg[0]["start"])
    talk = sum(ln["end"] - ln["start"] for ln in seg) / span  # how much of the clip has speech
    return min(1.0, 0.08 * excl + 0.04 * q + max(0.0, talk - 0.5))


# ---------------------------------------------------------------- scene cuts / final cut points

def _scene_cuts(video_path: str, t0: float, t1: float) -> List[float]:
    """Scene change times (absolute seconds) inside [t0, t1], read by ffmpeg from a small window."""
    if not video_path or t1 <= t0:
        return []
    try:
        proc = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-ss", f"{max(0.0, t0):.2f}", "-t", f"{t1 - t0:.2f}",
             "-i", video_path, "-an", "-vf", "scale=320:-2,select='gt(scene,0.3)',showinfo", "-f", "null", "-"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        err = proc.stderr.decode("utf-8", "ignore")
        return [max(0.0, t0) + float(m) for m in re.findall(r"pts_time:([\d.]+)", err)]
    except Exception:
        return []


def _cut_points(video_path: str, lines: List[dict], l0: int, l1: int) -> tuple[float, float]:
    first, last = lines[l0], lines[l1]
    prev_end = lines[l0 - 1]["end"] if l0 > 0 else 0.0
    next_start = lines[l1 + 1]["start"] if l1 + 1 < len(lines) else last["end"] + 3.0

    # start: a scene cut shortly before the first word (and after the previous line) is the cleanest
    lo = max(prev_end + 0.05, first["start"] - 1.5)
    start = max(lo, first["start"] - 0.3)
    cuts = [c for c in _scene_cuts(video_path, lo, first["start"] + 0.05) if lo <= c <= first["start"] + 0.05]
    if cuts:
        start = cuts[-1]
    # end: let the last word ring, end on a scene cut if one comes soon, never into the next line
    hi = min(next_start - 0.1, last["end"] + 1.5)
    end = max(last["end"] + 0.1, min(hi, last["end"] + 0.6))
    cuts = [c for c in _scene_cuts(video_path, last["end"], hi) if last["end"] + 0.1 <= c <= hi]
    if cuts:
        end = cuts[0]
    return round(max(0.0, start), 2), round(end, 2)


# ---------------------------------------------------------------- main entry

def _tokens_text(n: int) -> str:
    word = "токенов" if 11 <= n % 100 <= 14 else {1: "токен", 2: "токена", 3: "токена", 4: "токена"}.get(n % 10, "токенов")
    return f"{n} {word}"


def _eta_text(durations: List[float], calls_left: float) -> str:
    """«осталось около N мин», from how long the previous model calls really took."""
    if not durations:
        return "первая часть самая долгая: нейросеть ещё грузится"
    left = sum(durations) / len(durations) * calls_left
    return f"осталось около {max(1, int(round(left / 60)))} мин" if left >= 45 else "осталось меньше минуты"


def _candidate(m: dict, blk_ids: set, lines: List[dict], cats: List[str], min_len: float, max_len: float,
               curve, ref: float) -> Optional[dict]:
    """One answer item of the model -> a clip candidate fitted to the wanted length (None if unusable)."""
    try:
        key, a, z = int(m["key_line"]), int(m["first_line"]), int(m["last_line"])
        score = float(m.get("score", 5))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if key not in blk_ids:
        return None
    # the model sometimes mixes up the order or points far away: keep it near the key line
    a = max(key - 40, min(a, key))
    z = min(key + 15, max(z, key), len(lines) - 1)
    l0, l1 = _fit(lines, a, key, z, min_len, max_len)
    if any(lines[k]["music"] for k in range(l0, l1 + 1)):
        # trim song lines off the edges; drop if a song sits inside
        while l0 < key and lines[l0]["music"]:
            l0 += 1
        while l1 > key and lines[l1]["music"]:
            l1 -= 1
        if any(lines[k]["music"] for k in range(l0, l1 + 1)):
            return None
    start, end = lines[l0]["start"], lines[l1]["end"]
    if end - start < min(15.0, min_len * 0.6):
        return None
    ab = _audio_bonus(curve, start, end, ref)
    tb = _text_bonus(lines, l0, l1)
    llm = max(1.0, min(10.0, score))
    title = re.sub(r"\s+", " ", str(m.get("title") or "")).strip().strip('"«»')
    why = re.sub(r"\s+", " ", str(m.get("why") or "")).strip()
    return {
        "l0": l0, "l1": l1, "key": key, "start": start, "end": end,
        "llm": llm, "audio": round(ab, 2), "lively": round(tb, 2), "total": round(llm + ab + tb, 2),
        "category": m.get("category") if m.get("category") in cats else cats[0],
        "title": title[:70] or "Момент", "why": why[:160],
    }


def find_highlights(words_data: List[dict], model_name: str = DEFAULT_MODEL, categories: List[str] | None = None,
                    min_len: float = 25, max_len: float = 60, max_clips: int = 6,
                    video_path: str | None = None, on_progress: Callable[[float], None] | None = None,
                    report_path: str | None = None, cancel=None, num_ctx: int = DEFAULT_NUM_CTX,
                    on_status: Callable[[str], None] | None = None) -> List[dict]:
    """Returns [{title, start, end, explanation, category, score(1-5)}] in timeline order.

    An empty list means the AI honestly found nothing worth a clip. When the AI could not work at all
    (Ollama is off, the model is not installed, not enough memory, broken answers) AnalysisError is raised
    with a Russian text for the user. The model is unloaded from memory when the analysis ends or fails."""
    progress = on_progress or (lambda p: None)
    status = on_status or (lambda text: None)
    cats = [c for c in (categories or DEFAULT_CATEGORIES) if c in CATEGORIES] or DEFAULT_CATEGORIES
    min_len = float(min_len)
    max_len = float(max(max_len, min_len + 5))
    max_clips = max(1, int(max_clips or 6))
    num_ctx = normalize_num_ctx(num_ctx)

    words = clean_words(words_data)
    if len(words) < 10:
        print("Transcript is too short to find highlights.")
        return []
    lines = _split_lines(words)
    music = sum(1 for ln in lines if ln["music"])
    print(f"Transcript: {len(words)} words, {len(lines)} lines ({music} look like songs and are skipped).")

    # fail early and clearly if Ollama is off or the model is missing (before the slow audio analysis)
    model_name = resolve_model(model_name, installed_models())

    curve = loudness_curve(video_path) if video_path else None
    ref = _speech_ref(curve, lines)
    if curve:
        for ln in lines:
            ln["loud"] = not ln["music"] and _audio_bonus(curve, ln["start"], ln["end"], ref) >= 1.5
    progress(0.05)

    blocks = plan_blocks(lines, num_ctx, cats, min_len, max_len)
    if not blocks:
        print("ИИ: в серии почти нет речи, искать моменты негде.")
        return []
    state = {"asked": False}
    try:
        return _analyze(lines, blocks, model_name, cats, min_len, max_len, max_clips, num_ctx, curve, ref,
                        video_path, report_path, cancel, progress, status, state)
    finally:
        if state["asked"]:
            # give the video memory back to Whisper / FFmpeg (also after an error or a cancel)
            # (after a cancel do not hang on Ollama for long: it may still be busy with the dropped request)
            unload_model(model_name, 15.0 if cancel is not None and cancel.is_set() else 60.0)


def _analyze(lines, blocks, model_name, cats, min_len, max_len, max_clips, num_ctx, curve, ref,
             video_path, report_path, cancel, progress, status, state) -> List[dict]:
    def check_cancel():
        if cancel is not None and cancel.is_set():
            raise _cancelled()

    total = len(blocks)
    print(f"ИИ ({model_name}, контекст {num_ctx}) читает серию: частей {total}, "
          f"примерно по {(blocks[0][-1]['end'] - blocks[0][0]['start']) / 60:.0f} мин.")
    schema = _block_schema(cats)
    cands, calls, durations, failed, last_error = [], [], [], 0, None
    mem = {"info": None, "logged": False}
    for b, blk in enumerate(blocks):
        check_cancel()
        span = blk[-1]["end"] - blk[0]["start"]
        quota = _block_quota(span)
        eta = _eta_text(durations, total - b + 0.5)
        note = f"часть {b + 1} из {total} · ИИ читает текст… · {eta}"
        status(note)
        expected = max(60, _block_predict(quota) * 0.6)  # a typical answer, to move the bar inside the slice
        top = {"p": 0.05 + 0.8 * b / total}

        def on_tokens(n, b=b, eta=eta, expected=expected, top=top):
            status(f"часть {b + 1} из {total} · ИИ пишет ответ: {_tokens_text(n)}"
                   + (f" · {eta}" if durations else ""))
            top["p"] = max(top["p"], 0.05 + 0.8 * (b + min(0.95, n / expected)) / total)
            progress(top["p"])

        print(f"ИИ читает: {note} ({_fmt_t(blk[0]['start'])}–{_fmt_t(blk[-1]['end'])})")
        t0 = time.time()
        state["asked"] = True
        try:
            res = _ask(model_name, _block_prompt(blk, cats, min_len, max_len, quota), schema,
                       num_predict=_block_predict(quota), num_ctx=num_ctx, calls=calls, cancel=cancel,
                       on_tokens=on_tokens, mem=mem)
            if mem["info"] is None and not mem["logged"]:  # no piece was seen while it ran: ask once now
                mem["info"] = ollama_memory(model_name)
                mem["logged"] = True
                if mem["info"]:
                    print(memory_note(mem["info"]))
        except (BadAnswer, Stalled) as e:
            if isinstance(e, NeverStarted) and failed == b:  # nothing has worked yet: the rest would hang too
                raise AnalysisError(f"ИИ не смог разобрать серию: {e}") from None
            failed += 1
            last_error = e
            res = {}
            print(f"Ошибка ИИ в части {b + 1} из {total}: {e} Эту часть пропускаю.")
        durations.append(time.time() - t0)
        ids = {ln["i"] for ln in blk if not ln["music"]}
        moments = res.get("moments")
        for m in (moments if isinstance(moments, list) else [])[:quota]:
            c = _candidate(m, ids, lines, cats, min_len, max_len, curve, ref) if isinstance(m, dict) else None
            if c:
                c["block"] = b + 1
                cands.append(c)
        progress(0.05 + 0.8 * (b + 1) / total)
    if failed == total:
        raise AnalysisError(f"ИИ не смог разобрать серию: {last_error}")

    uniq = dedupe_candidates(cands)
    # only moments the model itself calls good; if there are none, at most two "ordinary" ones
    pool = [c for c in uniq if c["llm"] >= 6] or [c for c in uniq if c["llm"] >= 5][:2]
    pool = sorted(pool[: min(14, max(max_clips * 2, 8))], key=lambda c: c["start"])

    # compare the best ones side by side (block scores are not comparable between blocks)
    if len(pool) > 1:
        check_cancel()
        status(f"сравниваю {len(pool)} лучших моментов · {_eta_text(durations, 0.5)}")
        print(f"ИИ сравнивает между собой {len(pool)} лучших моментов...")
        try:
            res = _ask(model_name, _rank_prompt(pool, lines, num_ctx), _RANK_SCHEMA,
                       num_predict=_rank_predict(len(pool)), num_ctx=num_ctx, calls=calls, cancel=cancel)
        except AnalysisError as e:  # ranking is optional: the block results are not thrown away
            res = {}
            print(f"Ошибка ИИ при сравнении моментов: {e} Беру оценки по частям.")
        order = []
        ranking = res.get("ranking")
        for r in ranking if isinstance(ranking, list) else []:
            try:
                k = int(r["id"]) if isinstance(r, dict) else int(r)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if 0 <= k < len(pool) and k not in order:
                order.append(k)
        if order:
            n = len(pool)
            for pos, k in enumerate(order):
                pool[k]["rank"] = pos + 1
                # ranking counts as much as the block score; unranked ones get the lowest place
                pool[k]["total"] = round(pool[k]["total"] * 0.5 + 10 * (1 - pos / n) * 0.5 + 0.5 * pool[k]["audio"], 2)
            for c in pool:
                if "rank" not in c:
                    c["total"] = round(c["total"] * 0.5, 2)
    progress(0.92)

    chosen = select_clips(pool, max_clips, scene_gap=max(120.0, 2 * max_len))

    result = []
    for c in chosen:
        start, end = _cut_points(video_path, lines, c["l0"], c["l1"])
        c["cut"] = [start, end]
        result.append({
            "title": c["title"][:70],
            "start": start,
            "end": end,
            "explanation": c["why"],
            "category": c["category"],
            "score": max(1, min(5, int(round(c["total"] / 2)))),
        })
        print(f"Found highlight: '{c['title']}' ({start:.1f}s - {end:.1f}s), score {c['total']}")
    result.sort(key=lambda x: x["start"])
    if not result and failed:
        # part of the episode was never read properly: this is a failure, not "nothing found"
        raise AnalysisError(f"ИИ не смог разобрать {failed} из {total} частей серии и в остальных ничего не нашёл: {last_error}")
    if not result:
        print("ИИ прочитал серию и не нашёл сильных моментов.")

    if report_path:
        try:
            os.makedirs(os.path.dirname(report_path) or ".", exist_ok=True)
            with open(report_path, "w", encoding="utf-8") as f:
                json.dump({
                    "model": model_name, "num_ctx": num_ctx, "categories": cats, "min_len": min_len, "max_len": max_len,
                    "blocks": [[round(blk[0]["start"], 1), round(blk[-1]["end"], 1)] for blk in blocks],
                    "calls": calls, "failed_blocks": failed, "memory": mem["info"],
                    "song_lines": [[round(ln["start"], 1), ln["text"]] for ln in lines if ln["music"]],
                    "candidates": [{**{k: v for k, v in c.items() if k not in ("l0", "l1", "key")},
                                    "key_line": lines[c["key"]]["text"],
                                    "text": " ".join(ln["text"] for ln in lines[c["l0"]:c["l1"] + 1])}
                                   for c in sorted(uniq, key=lambda c: c["start"])],
                    "chosen": result,
                }, f, ensure_ascii=False, indent=1)
        except Exception as e:
            print(f"Could not write analysis report: {e}")
    progress(1.0)
    return result
