"""A tiny in-process GitHub REST API: just the issue-comment endpoints DeployRisk uses."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

LIST = re.compile(r"^/repos/([^/]+/[^/]+)/issues/(\d+)/comments(\?.*)?$")
ONE = re.compile(r"^/repos/([^/]+/[^/]+)/issues/comments/(\d+)$")
PAGE = 2  # small pages, so pagination is exercised


@dataclass
class FakeGitHub:
    url: str = ""
    comments: list[dict[str, Any]] = field(default_factory=list)
    requests: list[tuple[str, str, str | None]] = field(default_factory=list)  # method, path, auth
    fail_with: int | None = None


@contextmanager
def fake_github() -> Iterator[FakeGitHub]:
    state = FakeGitHub()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def _send(self, status: int, body: object, link: str | None = None) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if link:
                self.send_header("Link", link)
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(length)) if length else {}

        def _record(self) -> bool:
            state.requests.append((self.command, self.path, self.headers.get("Authorization")))
            if state.fail_with:
                self._send(state.fail_with, {"message": "nope"})
                return False
            return True

        def do_GET(self) -> None:
            if not self._record():
                return
            match = LIST.match(self.path)
            assert match
            found = re.search(r"[?&]page=(\d+)", self.path)
            page = int(found.group(1)) if found else 1
            items = [c for c in state.comments if c["issue"] == int(match.group(2))]
            chunk = items[(page - 1) * PAGE : page * PAGE]
            more = len(items) > page * PAGE
            base = self.path.split("?")[0]
            next_url = f"{state.url}{base}?per_page={PAGE}&page={page + 1}"
            link = f'<{next_url}>; rel="next"' if more else None
            self._send(200, chunk, link)

        def do_POST(self) -> None:
            if not self._record():
                return
            match = LIST.match(self.path)
            assert match
            comment = {"id": len(state.comments) + 1, "issue": int(match.group(2)),
                       "body": self._body()["body"]}  # fmt: skip
            comment["html_url"] = f"https://github.test/c/{comment['id']}"
            state.comments.append(comment)
            self._send(201, comment)

        def do_PATCH(self) -> None:
            if not self._record():
                return
            match = ONE.match(self.path)
            assert match
            comment = next(c for c in state.comments if c["id"] == int(match.group(2)))
            comment["body"] = self._body()["body"]
            self._send(200, comment)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
