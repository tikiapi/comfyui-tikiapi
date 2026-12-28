import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

TESTS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS)
for path in (ROOT, TESTS):
    if path not in sys.path:
        sys.path.insert(0, path)


class FakeAPI:
    """A local HTTP server standing in for api.tikiapi.com. Routes map (METHOD, path) to a list of answers,
    used in turn (the last one repeats). An answer is (status, body) or (status, body, headers), or a function of the
    request that returns one."""

    def __init__(self):
        self.routes = {}
        self.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def on(self, method, path, *answers):
        self.routes[(method, path)] = list(answers)

    def calls(self, method=None, path=None):
        return [
            r
            for r in self.requests
            if (method is None or r["method"] == method) and (path is None or r["path"] == path)
        ]

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def _handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _serve(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                api.requests.append({"method": method, "path": self.path, "headers": dict(self.headers), "body": body})
                answers = api.routes.get((method, self.path))
                if not answers:
                    status, payload, headers = (
                        404,
                        {"error": {"code": "not_found", "message": "Not found.", "retryable": False, "docs_url": ""}},
                        {},
                    )
                else:
                    answer = answers.pop(0) if len(answers) > 1 else answers[0]
                    if callable(answer):
                        answer = answer(api.requests[-1])
                    status, payload = answer[0], answer[1]
                    headers = answer[2] if len(answer) > 2 else {}
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", headers.pop("Content-Type", "application/json"))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._serve("GET")

            def do_POST(self):
                self._serve("POST")

        return Handler


@pytest.fixture
def api():
    fake = FakeAPI()
    yield fake
    fake.close()


@pytest.fixture
def client(api):
    from tikiapi_comfy.client import TikiClient

    return TikiClient("tk_test_secret_value_123", base_url=api.url, sleep=lambda s: None, timeout=5)
