"""Общие инструменты тестов.

1. Заглушки тяжёлых модулей (faster_whisper, webview, cv2): подставляются только если настоящих нет.
2. Shared tools of the analyzer tests. Nothing here (or in the tests) talks to a real Ollama, Whisper
   or FFmpeg: every network / process call of analyzer.py is blocked unless a test replaces it with a fake.
"""
import contextlib
import copy
import importlib.util
import json
import os
import random
import re
import sys
import types
from unittest import mock

import httpx
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _missing(name: str) -> bool:
    if name in sys.modules:
        return False
    try:
        return importlib.util.find_spec(name) is None
    except (ImportError, ValueError):
        return True


if _missing("faster_whisper"):
    mod = types.ModuleType("faster_whisper")
    mod.WhisperModel = mock.MagicMock(name="WhisperModel")
    sys.modules["faster_whisper"] = mod

for _name in ("webview", "cv2"):
    if _missing(_name):
        sys.modules[_name] = mock.MagicMock(name=_name)

import analyzer  # noqa: E402

# the real httpx entry points, before the autouse fixture below blocks them (only tests with a local stub use these)
import time  # noqa: E402

REAL_HTTPX = types.SimpleNamespace(Client=httpx.Client, get=httpx.get, post=httpx.post, sleep=time.sleep)

assert os.path.dirname(os.path.abspath(analyzer.__file__)) == ROOT, "tests must import analyzer.py of this checkout"


class FakeClient:
    """httpx.Client of analyzer._post: streams through analyzer.httpx.post, which is blocked or faked. The fake
    answer is a whole httpx.Response (one NDJSON line or an error), which also supports iter_lines()."""

    def __init__(self, timeout=None, **kw):
        self.timeout = timeout
        self.closed = False

    @contextlib.contextmanager
    def stream(self, method, url, json=None, **kw):
        yield analyzer.httpx.post(url, json=json, timeout=self.timeout)

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def no_real_calls(monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("a test tried to reach a real Ollama / ffmpeg")

    monkeypatch.setattr(analyzer.httpx, "post", blocked)
    monkeypatch.setattr(analyzer.httpx, "get", blocked)
    monkeypatch.setattr(analyzer.httpx, "Client", FakeClient)
    monkeypatch.setattr(analyzer.subprocess, "run", blocked)
    monkeypatch.setattr(analyzer.time, "sleep", lambda s: None)


_WORDS = ("я ты он она мы они никогда всегда сегодня завтра сила победа враг друг сердце клятва меч огонь "
          "тень свет дорога деревня учитель ученик правда ложь страх надежда битва мир война город ночь "
          "защитить уничтожить помнить забыть верить сражаться вернуться простить").split()


def make_words(minutes: float = 24.0, seed: int = 7) -> list:
    """Whisper-like words of a synthetic Russian episode: {"word", "start", "end", "probability"}."""
    rnd = random.Random(seed)
    words, t, total = [], 2.0, minutes * 60
    while t < total:
        n = rnd.randint(4, 9)
        for k in range(n):
            w = rnd.choice(_WORDS)
            if k == 0:
                w = w.capitalize()
            if k == n - 1:
                w += rnd.choice([".", ".", "!", "?"])
            dur = 0.22 + 0.02 * len(w)
            words.append({"word": " " + w, "start": round(t, 2), "end": round(t + dur, 2), "probability": 0.95})
            t += dur + 0.03
        t += rnd.choice([0.3, 0.4, 0.5, 0.9])
    return words


@pytest.fixture
def words():
    return make_words()


@pytest.fixture
def lines(words):
    return analyzer._split_lines(analyzer.clean_words(words))


def response(status=200, payload=None, url=analyzer.OLLAMA_URL, method="POST"):
    return httpx.Response(status, json=payload if payload is not None else {}, request=httpx.Request(method, url))


def answer(obj, **extra):
    """A normal /api/generate answer whose text is `obj` as JSON (or `obj` itself if it is a string)."""
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return response(200, {"response": text, "done": True, "done_reason": "stop",
                          "prompt_eval_count": 1000, "eval_count": 100, **extra})


def prompt_line_ids(prompt: str) -> list:
    return [int(x) for x in re.findall(r"^\[(\d+)\] ", prompt, flags=re.M)]


class FakeOllama:
    """Stands in for httpx.get / httpx.post of analyzer.py and remembers every request."""

    def __init__(self, monkeypatch, models=("qwen-uncensored:latest",), moments=None, ranking=None):
        self.models = list(models)
        self.moments = moments or (lambda ids, n: [])   # (line ids of the block, block number) -> moments
        self.ranking = ranking                          # (number of candidates) -> list of ids
        self.posts, self.gets, self.queue = [], [], []
        self.ps_size, self.ps_vram = 10 * 1024 ** 3, 10 * 1024 ** 3   # what /api/ps says about the loaded model
        monkeypatch.setattr(analyzer.httpx, "post", self.post)
        monkeypatch.setattr(analyzer.httpx, "get", self.get)

    # requests by kind
    @property
    def generate(self):
        return [b for b in self.posts if b.get("keep_alive") != 0]

    @property
    def blocks(self):
        return [b for b in self.generate if "moments" in b["format"]["properties"]]

    @property
    def unloads(self):
        return [b for b in self.posts if b.get("keep_alive") == 0]

    def get(self, url, **kw):
        self.gets.append(url)
        if url.endswith("/api/ps"):
            return response(200, {"models": [{"name": m, "size": self.ps_size, "size_vram": self.ps_vram}
                                             for m in self.models]}, url=url, method="GET")
        return response(200, {"models": [{"name": m} for m in self.models]}, url=url, method="GET")

    def post(self, url, json=None, **kw):
        body = copy.deepcopy(json)
        body["_timeout"] = kw.get("timeout")
        self.posts.append(body)
        if body.get("keep_alive") == 0:
            return response(200, {"response": "", "done": True, "done_reason": "unload"})
        if self.queue:
            item = self.queue.pop(0)
            if isinstance(item, Exception):
                raise item
            if item is not None:   # None = answer this call normally
                return item
        if "moments" in body["format"]["properties"]:
            return answer({"moments": self.moments(prompt_line_ids(body["prompt"]), len(self.blocks))})
        n = len(re.findall(r"^#\d+ ", body["prompt"], flags=re.M))
        return answer({"ranking": self.ranking(n) if self.ranking else list(range(n))})


@pytest.fixture
def fake(monkeypatch):
    return lambda **kw: FakeOllama(monkeypatch, **kw)


def moment(ids, at, score=8, category="hype", title="Он не ждал такого ответа", why="дерзкий вызов и резкий ответ"):
    """A model answer item whose key line sits at the share `at` (0..1) of the block."""
    k = min(len(ids) - 1, max(0, int(len(ids) * at)))
    return {"key_line": ids[k], "first_line": ids[max(0, k - 6)], "last_line": ids[min(len(ids) - 1, k + 1)],
            "category": category, "why": why, "score": score, "title": title}
