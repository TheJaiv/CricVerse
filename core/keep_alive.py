"""Tiny HTTP endpoint so Render (and uptime monitors) see an open port.

This used to be a Flask app. Flask + Werkzeug cost several MB of RAM to answer one
fixed string, so it is now the standard library's threaded HTTP server on a daemon
thread.
Any GET or HEAD on any path answers 200, so a health check configured on a
different path, or a monitor that sends HEAD, still sees the bot as up.
"""
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_BODY = b"Cricket Bot is alive and running!"


class _Handler(BaseHTTPRequestHandler):
    timeout = 5   # a stalled client must not hold a connection open forever

    def _headers(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(_BODY)))
        self.end_headers()

    def do_GET(self):
        self._headers()
        self.wfile.write(_BODY)

    def do_HEAD(self):
        self._headers()

    def log_message(self, format, *args):
        pass  # uptime pings every few minutes would flood the Render log


def keep_alive(port=None):
    """Serve the alive message on 0.0.0.0:port (default $PORT or 8080) in the
    background. Returns the server, or None if the port could not be bound."""
    if port is None:
        port = int(os.environ.get("PORT", 8080))
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", port), _Handler)
        srv.daemon_threads = True   # one slow client never blocks the health check
    except OSError as e:
        print(f"Keep-alive server failed to bind :{port}: {e}")
        return None
    threading.Thread(target=srv.serve_forever, name="keep-alive", daemon=True).start()
    return srv
