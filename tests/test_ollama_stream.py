"""Streaming requests to Ollama against a REAL tiny local HTTP stub (127.0.0.1, random port) that speaks NDJSON like
/api/generate does. Never the real Ollama: analyzer.OLLAMA_URL / OLLAMA_BASE point at the stub."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import analyzer
from analyzer import AnalysisError
from conftest import REAL_HTTPX

SCHEMA = {"type": "object", "properties": {"moments": {"type": "array"}}}
ANSWER = json.dumps({"moments": []})


def chunk(text):
    return {"model": "m", "response": text, "done": False}


def done(reason="stop", prompt=1000, answer=100):
    return {"model": "m", "response": "", "done": True, "done_reason": reason,
            "prompt_eval_count": prompt, "eval_count": answer}


class Stub:
    """plan: one callable per POST /api/generate, called as plan(handler); `ps` is the /api/ps answer."""

    def __init__(self):
        self.plans, self.bodies = [], []
        self.disconnected = threading.Event()
        self.ps = {"models": []}
        self.ps_status = 200
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                data = json.dumps(stub.ps).encode()
                self.send_response(stub.ps_status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.bodies.append(body)
                stub.plans.pop(0)(self)

            # helpers for plans
            def start(self, status=200):
                self.send_response(status)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()

            def send(self, obj):
                self.wfile.write((json.dumps(obj) + "\n").encode())
                self.wfile.flush()

            def pause(self, seconds):
                """Sleeps; False as soon as the client has gone away."""
                end = time.time() + seconds
                while time.time() < end:
                    REAL_HTTPX.sleep(0.02)
                    self.connection.setblocking(False)
                    try:
                        if self.connection.recv(1) == b"":
                            stub.disconnected.set()
                            return False
                    except BlockingIOError:
                        pass
                    except OSError:
                        stub.disconnected.set()
                        return False
                    finally:
                        self.connection.setblocking(True)
                return True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def normal(handler):
    handler.start()
    half = len(ANSWER) // 2
    handler.send(chunk(ANSWER[:half]))
    handler.send(chunk(ANSWER[half:]))
    handler.send(done())


@pytest.fixture
def stub(monkeypatch):
    s = Stub()
    monkeypatch.setattr(analyzer.httpx, "Client", REAL_HTTPX.Client)
    monkeypatch.setattr(analyzer.httpx, "get", REAL_HTTPX.get)
    monkeypatch.setattr(analyzer, "OLLAMA_BASE", s.base)
    monkeypatch.setattr(analyzer, "OLLAMA_URL", s.base + "/api/generate")
    monkeypatch.setattr(analyzer, "FIRST_CHUNK_TIMEOUT", 0.7)
    monkeypatch.setattr(analyzer, "STALL_TIMEOUT", 0.7)
    monkeypatch.setattr(analyzer, "TOTAL_TIMEOUT", 30.0)
    monkeypatch.setattr(analyzer, "WATCH_POLL", 0.05)
    monkeypatch.setattr(analyzer, "TOKENS_EVERY", 0.1)
    yield s
    s.close()


def ask(**kw):
    return analyzer._ask("m", "привет", SCHEMA, num_predict=100, num_ctx=8192, **kw)


def test_normal_stream(stub):
    stub.plans.append(normal)
    calls = []
    assert ask(calls=calls) == {"moments": []}
    body = stub.bodies[0]
    assert body["stream"] is True and body["format"] == SCHEMA and body["think"] is False
    assert calls[0]["prompt_tokens"] == 1000 and calls[0]["answer_tokens"] == 100 and calls[0]["done_reason"] == "stop"


def test_slow_chunks_report_tokens(stub):
    def slow(h):
        h.start()
        for piece in ('{"moments"', ": ", "[", "]", "}"):
            h.send(chunk(piece))
            REAL_HTTPX.sleep(0.15)
        h.send(done())

    stub.plans.append(slow)
    seen = []
    assert ask(on_tokens=seen.append) == {"moments": []}
    assert len(seen) >= 2 and seen == sorted(seen) and seen[-1] == 5


def test_no_first_chunk_times_out_with_a_clear_message(stub):
    stub.plans.append(lambda h: (h.start(), h.pause(5)))
    t0 = time.time()
    with pytest.raises(analyzer.NeverStarted) as e:
        ask()
    assert time.time() - t0 < 4
    assert "не начала отвечать" in str(e.value) and "видеопамяти" in str(e.value) and "контекст" in str(e.value)
    assert stub.disconnected.wait(3), "the client closes the connection"


def test_stall_in_the_middle_of_the_answer(stub):
    def stalls(h):
        h.start()
        h.send(chunk('{"moments"'))
        h.pause(5)

    stub.plans.append(stalls)
    with pytest.raises(AnalysisError) as e:
        ask()
    assert "замолчала посреди ответа" in str(e.value) and "не начала" not in str(e.value)
    assert isinstance(e.value, analyzer.Stalled) and not isinstance(e.value, analyzer.NeverStarted)


def test_error_line_in_the_stream(stub):
    def broken(h):
        h.start()
        h.send(chunk('{"mom'))
        h.send({"error": "model runner has unexpectedly stopped, this may be due to resource limitations"})

    stub.plans.append(broken)
    with pytest.raises(AnalysisError) as e:
        ask()
    assert "Ollama" in str(e.value)


def test_out_of_memory_error_line_gets_the_memory_text(stub):
    stub.plans.append(lambda h: (h.start(), h.send({"error": "CUDA error: out of memory"})))
    with pytest.raises(AnalysisError) as e:
        ask()
    assert "не хватило памяти" in str(e.value)


def test_stream_that_just_ends_is_a_lost_connection(stub):
    stub.plans.append(lambda h: (h.start(), h.send(chunk('{"mom'))))
    with pytest.raises(AnalysisError) as e:
        ask()
    assert "оборвалась" in str(e.value)


def test_400_about_think_retries_without_think(stub):
    def refuse(h):
        h.start(400)
        h.send({"error": '"m" does not support thinking'})

    stub.plans += [refuse, normal]
    assert ask() == {"moments": []}
    assert "think" in stub.bodies[0] and "think" not in stub.bodies[1]
    assert stub.bodies[1]["format"] == SCHEMA


def test_400_about_format_falls_back_to_plain_json(stub):
    stub.plans += [lambda h: (h.start(400), h.send({"error": "invalid format"})), normal]
    assert ask() == {"moments": []}
    assert stub.bodies[1]["format"] == "json"


def test_cancel_during_the_stream_is_fast_and_closes_the_connection(stub):
    def endless(h):
        h.start()
        for _ in range(100):
            h.send(chunk("x"))
            if not h.pause(0.1):
                return

    stub.plans.append(endless)
    cancel = threading.Event()
    threading.Timer(0.4, cancel.set).start()
    t0 = time.time()
    with pytest.raises(Exception) as e:
        ask(cancel=cancel)
    assert type(e.value).__name__ in ("Cancelled", "_Cancelled")
    assert time.time() - t0 < 2
    assert stub.disconnected.wait(3), "Ollama sees the client go away and stops generating"


def test_done_reason_length_retries_with_bigger_num_predict(stub):
    def cut(h):
        h.start()
        h.send(chunk('{"moments": [{"key_li'))
        h.send(done("length", answer=100))

    stub.plans += [cut, normal]
    calls = []
    assert ask(calls=calls) == {"moments": []}
    assert stub.bodies[0]["options"]["num_predict"] == 100 and stub.bodies[1]["options"]["num_predict"] == 200
    assert [c["done_reason"] for c in calls] == ["length", "stop"]


def test_ollama_is_not_running(monkeypatch):
    monkeypatch.setattr(analyzer.httpx, "Client", REAL_HTTPX.Client)
    monkeypatch.setattr(analyzer, "OLLAMA_URL", "http://127.0.0.1:9/api/generate")  # nothing listens on the discard port
    with pytest.raises(AnalysisError) as e:
        ask()
    assert "Ollama" in str(e.value)


# ------------------------------------------------------------------ /api/ps

GB = 1024 ** 3


def test_ps_parsing(stub):
    stub.ps = {"models": [{"name": "other:latest", "size": 5 * GB, "size_vram": 5 * GB},
                          {"name": "qwen2.5:14b", "model": "qwen2.5:14b", "size": 11 * GB, "size_vram": 9 * GB}]}
    mem = analyzer.ollama_memory("qwen2.5:14b")
    assert mem == {"size_gb": 11.0, "vram_gb": 9.0, "gpu_percent": 82}
    note = analyzer.memory_note(mem)
    assert "11.0 ГБ" in note and "82%" in note and "на процессоре" in note and "контекст" in note
    stub.ps = {"models": [{"name": "m:latest", "size": 4 * GB, "size_vram": 4 * GB}]}
    mem = analyzer.ollama_memory("m")
    assert mem["gpu_percent"] == 100 and "процессоре" not in analyzer.memory_note(mem)


def test_ps_errors_are_ignored(stub):
    assert analyzer.ollama_memory("m") is None, "the model is not listed"
    stub.ps_status = 500
    assert analyzer.ollama_memory("m") is None
    stub.ps_status, stub.ps = 200, {"models": [{"name": "m", "size": 0}]}
    assert analyzer.ollama_memory("m") is None


def test_memory_share_goes_into_the_timer_error_and_the_log_once(stub, capsys):
    stub.ps = {"models": [{"name": "m", "size": 13 * GB, "size_vram": 8 * GB}]}
    stub.plans.append(lambda h: (h.start(), h.pause(5)))
    mem = {"info": None, "logged": False}
    with pytest.raises(analyzer.NeverStarted) as e:
        ask(mem=mem)
    assert "на видеокарте 62%" in str(e.value) and "на процессоре" in str(e.value)
    assert capsys.readouterr().out.count("Нейросеть в памяти") == 1, "logged once"


def test_memory_share_is_logged_on_the_first_piece(stub, capsys):
    stub.ps = {"models": [{"name": "m", "size": 4 * GB, "size_vram": 4 * GB}]}

    def slow(h):
        h.start()
        h.send(chunk(ANSWER))
        REAL_HTTPX.sleep(0.4)
        h.send(done())

    stub.plans.append(slow)
    mem = {"info": None, "logged": False}
    assert ask(mem=mem) == {"moments": []}
    assert mem["info"]["gpu_percent"] == 100 and capsys.readouterr().out.count("Нейросеть в памяти") == 1
