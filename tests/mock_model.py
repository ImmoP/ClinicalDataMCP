"""Mock local model endpoint: a real HTTP server, scripted per test."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class Reply:
    message: dict[str, Any]
    status: int = 200
    delay: float = 0.0


@dataclass
class MockModel:
    """Scripted OpenAI-compatible endpoint bound to 127.0.0.1 on an ephemeral port."""

    replies: list[Reply] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    models: list[str] = field(default_factory=lambda: ["mock-qwen"])
    redirect_to: str | None = None
    port: int = 0

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def next_reply(self) -> Reply:
        if not self.replies:
            return Reply({"content": "no further reply scripted", "tool_calls": None})
        reply = self.replies.pop(0)
        # Accept a bare message dict as a convenience.
        return reply if isinstance(reply, Reply) else Reply(reply)

    def tool_call(
        self, name: str, arguments: dict[str, Any] | str, call_id: str = "call_1"
    ) -> None:
        arguments = arguments if isinstance(arguments, str) else json.dumps(arguments)
        self.replies.append(
            Reply(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": arguments},
                        }
                    ],
                }
            )
        )

    def say(self, content: str) -> None:
        self.replies.append(Reply({"role": "assistant", "content": content}))


class _Handler(BaseHTTPRequestHandler):
    model: MockModel

    def log_message(self, *args: Any) -> None:  # silence test output
        pass

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        if self.path.endswith("/models"):
            body = json.dumps({"data": [{"id": name} for name in self.model.models]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        self.model.requests.append(json.loads(raw or b"{}"))
        if self.model.redirect_to:
            self.send_response(307)
            self.send_header("Location", self.model.redirect_to)
            self.end_headers()
            return
        reply = self.model.next_reply()
        import time

        time.sleep(reply.delay)
        body = json.dumps({"choices": [{"message": reply.message}]}).encode()
        self.send_response(reply.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def serve(model: MockModel) -> Iterator[MockModel]:
    handler = type("Handler", (_Handler,), {"model": model})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    model.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield model
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
