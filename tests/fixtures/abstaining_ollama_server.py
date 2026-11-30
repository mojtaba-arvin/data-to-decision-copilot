from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


_MODEL = "d2d-ci-abstaining-model"
_ABSTENTION = {
    "status": "abstain",
    "reason_code": "unsupported_or_ambiguous",
}


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path != "/api/tags":
            self.send_error(404)
            return
        self._send_json({"models": [{"name": _MODEL}]})

    def do_POST(self) -> None:
        if self.path != "/api/generate":
            self.send_error(404)
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_error(400)
            return
        if not 0 <= content_length <= 131_072:
            self.send_error(413)
            return
        self.rfile.read(content_length)
        self._send_json({
            "response": json.dumps(_ABSTENTION, separators=(",", ":")),
            "done": True,
        })

    def log_message(self, _format: str, *_args: object) -> None:
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 11434), Handler).serve_forever()
