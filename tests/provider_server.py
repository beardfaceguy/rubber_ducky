"""A local HTTP server that answers like a model provider.

Usage tests run the real provider packages against it, because the packages
decide which counts reach us and in what form.
"""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from typing import Any

APPROVAL = {"round": 1, "position": "AGREE", "verdict": "APPROVE"}
INVALID = {**APPROVAL, "verdict": "NOT-A-VERDICT"}

Reply = tuple[int, dict[str, Any]]


class ProviderServer:
    """Replies in order; ``before_reply`` runs before each one is sent."""

    def __init__(self, replies: list[Callable[[dict[str, Any]], Reply]]) -> None:
        self.replies = replies
        self.requests: list[dict[str, Any]] = []
        self.before_reply: Callable[[], object] = lambda: None
        self.base_url = ""
        self._lock = Lock()

    def answer(self, request: dict[str, Any]) -> Reply:
        with self._lock:
            reply = self.replies[len(self.requests)]
            self.requests.append(request)
        self.before_reply()
        return reply(request)


@contextmanager
def provider_server(
    *replies: Callable[[dict[str, Any]], Reply],
) -> Iterator[ProviderServer]:
    fake = ProviderServer(list(replies))

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            status, payload = fake.answer(json.loads(body))
            content = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fake.base_url = f"http://127.0.0.1:{server.server_port}"
    thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def anthropic_reply(
    usage: dict[str, Any] | None,
    review: dict[str, Any] = APPROVAL,
) -> Callable[[dict[str, Any]], Reply]:
    def reply(request: dict[str, Any]) -> Reply:
        payload = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": request["model"],
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": request["tools"][0]["name"],
                    "input": review,
                }
            ],
            "stop_reason": "tool_use",
            "stop_sequence": None,
        }
        return 200, payload if usage is None else {**payload, "usage": usage}

    return reply


def anthropic_json_reply(
    text: str = json.dumps(APPROVAL),
    stop_reason: str = "end_turn",
) -> Callable[[dict[str, Any]], Reply]:
    """An answer to a request for JSON output, after the model's thinking."""

    def reply(request: dict[str, Any]) -> Reply:
        return 200, {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": request["model"],
            "content": [
                {"type": "thinking", "thinking": "", "signature": "signed"},
                {"type": "text", "text": text},
            ],
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }

    return reply


def chat_completions_reply(
    usage: dict[str, Any] | None,
    review: dict[str, Any] = APPROVAL,
) -> Callable[[dict[str, Any]], Reply]:
    """An OpenAI or OpenRouter chat completion."""

    def reply(request: dict[str, Any]) -> Reply:
        message: dict[str, Any] = {"role": "assistant", "content": None}
        if request.get("tools"):
            message["tool_calls"] = [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": request["tools"][0]["function"]["name"],
                        "arguments": json.dumps(review),
                    },
                }
            ]
        else:
            message["content"] = json.dumps(review)
        payload = {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": request["model"],
            "system_fingerprint": None,
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        }
        return 200, payload if usage is None else {**payload, "usage": usage}

    return reply


def openai_responses_reply(
    usage: dict[str, Any] | None,
) -> Callable[[dict[str, Any]], Reply]:
    def reply(request: dict[str, Any]) -> Reply:
        return 200, {
            "id": "resp_1",
            "object": "response",
            "created_at": 1,
            "model": request["model"],
            "status": "completed",
            "error": None,
            "output": [
                {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(APPROVAL),
                            "annotations": [],
                        }
                    ],
                }
            ],
            "parallel_tool_calls": False,
            "tool_choice": "auto",
            "tools": [],
            "usage": usage,
        }

    return reply


def error_reply(_request: dict[str, Any]) -> Reply:
    return 400, {
        "type": "error",
        "error": {"type": "invalid_request_error", "message": "rejected"},
    }
