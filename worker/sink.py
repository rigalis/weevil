"""Loopback HTTP sink for the Python worker image."""

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

log_path = Path(sys.argv[1])
ready_path = Path(sys.argv[2])


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self._record()

    def do_POST(self):  # noqa: N802
        self._record()

    def _record(self):
        length = min(int(self.headers.get("Content-Length", "0")), 4096)
        body = self.rfile.read(length).decode("utf-8", "replace")
        event = {"at": time.time(), "method": self.command, "path": self.path,
                 "body": body}
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 8765), Handler)
ready_path.write_text("ready\n")
server.serve_forever()
