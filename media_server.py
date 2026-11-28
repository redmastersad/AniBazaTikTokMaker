"""Tiny local HTTP server that lets the webview play finished clips in a <video> tag.

Thumbnails are small and go to the page as data: URIs, but whole videos must not: <video> needs a URL with
Range support to seek. So the clips folder is served on 127.0.0.1 (random port, random token in the path),
read-only, only *.mp4 files directly inside the folder. Works in the pywebview window and in browser mode alike.
"""
from __future__ import annotations

import os
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlsplit

CHUNK = 256 * 1024


class MediaServer:
    def __init__(self, get_dir):
        """get_dir() -> current clips folder (it can change in the settings)."""
        self.get_dir = get_dir
        self.token = secrets.token_urlsafe(12)
        self._server = None
        self._lock = threading.Lock()

    # -- public
    def url_for(self, filename: str) -> str:
        self._ensure()
        fn = os.path.basename(filename)
        try:
            v = int(os.path.getmtime(os.path.join(self.get_dir(), fn)))
        except OSError:
            v = 0
        return f"http://127.0.0.1:{self._server.server_address[1]}/{self.token}/{quote(fn)}?v={v}"

    def resolve(self, url_path: str):
        """/<token>/<file>.mp4 -> absolute path inside the clips folder, or None."""
        parts = unquote(urlsplit(url_path).path).split("/")
        if len(parts) != 3 or parts[0] != "" or not secrets.compare_digest(parts[1].encode("utf-8"), self.token.encode("utf-8")):
            return None
        fn = parts[2]
        if fn != os.path.basename(fn) or not fn.lower().endswith(".mp4") or fn.startswith("."):
            return None
        path = os.path.join(self.get_dir(), fn)
        return path if os.path.isfile(path) else None

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server = None

    # -- internals
    def _ensure(self):
        with self._lock:
            if self._server is not None:
                return
            owner = self

            class Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, *a):
                    pass

                def do_HEAD(self):
                    self._serve(head=True)

                def do_GET(self):
                    self._serve(head=False)

                def _serve(self, head):
                    path = owner.resolve(self.path)
                    if not path:
                        self.send_error(404)
                        return
                    size = os.path.getsize(path)
                    start, end, status = 0, size - 1, 200
                    rng = self.headers.get("Range")
                    if rng:
                        m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
                        if not m or (not m.group(1) and not m.group(2)):
                            self.send_error(416)
                            return
                        if m.group(1):
                            start = int(m.group(1))
                            if m.group(2):
                                end = min(int(m.group(2)), size - 1)
                        else:                                   # "-N": the last N bytes
                            start = max(0, size - int(m.group(2)))
                        if start >= size or start > end:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        status = 206
                    length = end - start + 1 if size else 0
                    self.send_response(status)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(length))
                    self.send_header("Cache-Control", "no-store")
                    if status == 206:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.end_headers()
                    if head or not length:
                        return
                    try:
                        # the file is opened per chunk and closed at once: a re-render (os.replace) never waits for a player
                        pos, left = start, length
                        while left > 0:
                            with open(path, "rb") as f:
                                f.seek(pos)
                                buf = f.read(min(CHUNK, left))
                            if not buf:
                                break
                            self.wfile.write(buf)
                            pos += len(buf)
                            left -= len(buf)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        pass  # the player seeked away or was closed

            self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            self._server.daemon_threads = True
            threading.Thread(target=self._server.serve_forever, daemon=True).start()
