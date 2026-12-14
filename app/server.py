"""
Tiny local HTTP API + static file server for the Synk desktop app.

Binds to 127.0.0.1 only and requires a per-launch random token on every
/api request, so other local web pages can't talk to it.
"""
from __future__ import annotations

import json
import mimetypes
import secrets
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Tuple
from urllib.parse import parse_qs, urlparse

from service import ApiError, Reminder, SynkService, parse_day, send_notification
from logic import SynkError

STATIC_DIR = Path(__file__).resolve().parent / "static"


class SynkServer:
    def __init__(self, service: SynkService, reminder: Reminder, port: int = 0, token: str = None):
        self.service = service
        self.reminder = reminder
        self.token = token or secrets.token_urlsafe(24)
        self.on_focus: Callable[[], None] = None  # set by main.py to raise the window
        handler = self._make_handler()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
        self.httpd.daemon_threads = True

    @property
    def port(self) -> int:
        return self.httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?token={self.token}"

    def start(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, name="synk-http", daemon=True).start()

    def stop(self) -> None:
        self.httpd.shutdown()

    # -- routing ----------------------------------------------------------

    def routes(self) -> Dict[Tuple[str, str], Callable[[Dict[str, str], Dict[str, Any]], Any]]:
        s, r = self.service, self.reminder

        def connect(q, b):
            status = s.connect()
            r.poke()
            return status

        def save(q, b):
            result = s.save_entry(b)
            r.poke()
            return result

        def update(q, b):
            result = s.update_entry(b)
            r.poke()
            return result

        def delete(q, b):
            result = s.delete_entry(b)
            r.poke()
            return result

        def focus(q, b):
            if self.on_focus:
                self.on_focus()
            return {"ok": True}

        def test_notification(q, b):
            send_notification("Synk", "Notifications are working.", "This is a test reminder.")
            return {"ok": True}

        return {
            ("GET", "/api/status"): lambda q, b: s.status(),
            ("POST", "/api/connect"): connect,
            ("GET", "/api/day"): lambda q, b: s.day(parse_day(q.get("date"))),
            ("GET", "/api/week"): lambda q, b: s.week(parse_day(q.get("date"))),
            ("GET", "/api/projects"): lambda q, b: s.projects(parse_day(q.get("date")), q.get("refresh") == "1"),
            ("POST", "/api/duration"): lambda q, b: s.duration(
                b.get("start", ""), b.get("end", ""), b.get("project_id"),
                parse_day(b.get("date")), b.get("links"), b.get("comment")),
            ("POST", "/api/entries"): save,
            ("POST", "/api/entries/update"): update,
            ("POST", "/api/entries/delete"): delete,
            ("GET", "/api/connectors/options"): lambda q, b: s.connector_options(
                q.get("connector", ""), q.get("field", ""), q.get("project_id") or None, parse_day(q.get("date"))),
            ("GET", "/api/connectors/check"): lambda q, b: s.connector_check(
                q.get("connector", ""), q.get("field", ""), q.get("value", "")),
            ("GET", "/api/settings"): lambda q, b: s.get_settings(),
            ("POST", "/api/settings"): lambda q, b: (s.save_settings(b), r.poke())[0],
            ("GET", "/api/reminder"): lambda q, b: r.snapshot(),
            ("POST", "/api/reminder"): lambda q, b: r.update(b),
            ("POST", "/api/reminder/check"): lambda q, b: (r.check(), r.snapshot())[1],
            ("POST", "/api/reminder/test"): test_notification,
            ("POST", "/api/focus"): focus,
        }

    def _make_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "Synk"
            routes = server.routes()

            def log_message(self, fmt, *args):  # keep the console quiet
                pass

            def _send(self, status: int, body: bytes, content_type: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, status: int, data: Any) -> None:
                self._send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

            def _static(self, path: str) -> None:
                name = "index.html" if path in ("", "/") else path.lstrip("/")
                target = (STATIC_DIR / name).resolve()
                if STATIC_DIR not in target.parents or not target.is_file():
                    self._send(404, b"Not found", "text/plain")
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
                    ctype += "; charset=utf-8"
                self._send(200, target.read_bytes(), ctype)

            def _handle(self, method: str) -> None:
                parsed = urlparse(self.path)
                if not parsed.path.startswith("/api/"):
                    if method == "GET":
                        self._static(parsed.path)
                    else:
                        self._send(405, b"Method not allowed", "text/plain")
                    return

                if not secrets.compare_digest(self.headers.get("X-Synk-Token", ""), server.token):
                    self._json(403, {"error": "Forbidden"})
                    return

                route = self.routes.get((method, parsed.path))
                if route is None:
                    self._json(404, {"error": f"Unknown endpoint {method} {parsed.path}"})
                    return

                query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
                body: Dict[str, Any] = {}
                if method == "POST":
                    length = int(self.headers.get("Content-Length") or 0)
                    if length:
                        try:
                            body = json.loads(self.rfile.read(length).decode("utf-8"))
                        except ValueError:
                            self._json(400, {"error": "Invalid JSON body."})
                            return

                try:
                    self._json(200, route(query, body))
                except ApiError as e:
                    self._json(e.status, {"error": str(e)})
                except SynkError as e:
                    self._json(502, {"error": str(e)})
                except Exception as e:
                    traceback.print_exc(file=sys.stderr)
                    self._json(500, {"error": f"Unexpected error: {e}"})

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        return Handler
