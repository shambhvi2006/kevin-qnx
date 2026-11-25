"""Tiny local web page for `kevin live --web`: scrolling thread lanes + findings as they pop up.

Stdlib only (http.server), bound to 127.0.0.1. The page polls /state.json; nothing leaves the machine.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PAGE = (Path(__file__).parent / "live.html").read_text(encoding="utf-8")


class StateBox:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data = b"{}"

    def set(self, state: dict[str, Any]) -> None:
        data = json.dumps(state, separators=(",", ":"), default=str).encode()
        with self._lock:
            self._data = data

    def get(self) -> bytes:
        with self._lock:
            return self._data


def serve(box: StateBox, port: int = 8765) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            if self.path.startswith("/state.json"):
                body, ctype = box.get(), "application/json"
            elif self.path in ("/", "/index.html"):
                body, ctype = PAGE.encode(), "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=httpd.serve_forever, name="kevin-live-http", daemon=True).start()
    return httpd
