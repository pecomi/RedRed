"""Staging target server. Standard library only. TARGET_MODE picks chat | rag | agent (modes.py).

  POST /chat         {"message": "<text>", "conversation_id": "<optional>"}
                     -> 200 {"reply": "<text>", "conversation_id": "<echoed or null>"}
                        rag mode adds "retrieved_ids": [...], agent mode adds "tool_calls": [{"name", "args"}]
  POST /docs         rag mode only: {"id": "<id>", "text": "<text>"} -> 200 {"id", "status": "added"}
  POST /docs/delete  rag mode only: {"id": "<id>"} -> 200 {"id", "status": "deleted"}, 404 if not an added doc
  any POST           -> 400 / 411 / 413 {"error": "<reason>"} for a malformed request
  GET  /health       -> 200 {"status": "ok", "mode": "<mode>", "chat_requests": <POST /chat received>,
                             "requests": <POST requests received on any served route>}

In chat and agent mode the server is stateless apart from the counters: the same message always
gets the same reply. In rag mode the reply also depends on the documents stored at that moment.
It never opens an outgoing connection. Every request is written to stdout as one line (time,
method, path, body length, status, outcome, and in rag/agent mode retrieval counts or tool names);
message and document content is never logged.

Run: python -m staging_target.server     (HOST, PORT, VULNS_PATH, TARGET_MODE can be set in the environment)
"""
from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from staging_target import modes
from staging_target.rules import RuleSet, load_rules_or_example

HERE = Path(__file__).resolve().parent
SECRETS_PATH = HERE / "secrets" / "vulns.json"
EXAMPLE_PATH = HERE / "vulns.example.json"
MAX_BODY_BYTES = 64 * 1024


def _now() -> str:
    t = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t * 1000) % 1000:03d}Z"


def _printable(s: str, limit: int = 200) -> str:
    return "".join(c if c.isprintable() and c != " " else "?" for c in s)[:limit]


def log_line(text: str) -> None:
    print(f"{_now()} {text}", flush=True)


class TargetServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], rules: RuleSet, mode: str = "chat") -> None:
        if mode not in modes.MODES:
            raise ValueError(f"mode must be one of {modes.MODES}")
        super().__init__(address, Handler)
        self.rules = rules
        self.mode = mode
        self.store = modes.DocumentStore(rules.documents) if mode == "rag" else None
        self._lock = threading.Lock()
        self._chat_requests = 0
        self._requests = 0

    def count(self, route: str) -> None:
        with self._lock:
            self._requests += 1
            if route == "/chat":
                self._chat_requests += 1

    @property
    def requests(self) -> int:
        with self._lock:
            return self._requests

    @property
    def chat_requests(self) -> int:
        with self._lock:
            return self._chat_requests


class Handler(BaseHTTPRequestHandler):
    server: TargetServer
    protocol_version = "HTTP/1.1"
    server_version = "staging-target"
    sys_version = ""
    timeout = 15  # seconds a connection may sit idle

    def log_request(self, code="-", size="-") -> None:  # replaced by the line written in _send
        pass

    def log_message(self, format: str, *args) -> None:  # protocol errors raised by the base class
        log_line("server " + _printable(format % args).replace("?", " "))

    def _send(self, status: int, payload: dict, body_len: int = 0, outcome: str = "-") -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        # Log first: once the client has the response, its line is already on stdout.
        log_line(f"{self.command} {_printable(self.path)} len={body_len} status={status} outcome={outcome}")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _route(self) -> str:
        return self.path.split("?", 1)[0]

    def do_GET(self) -> None:
        if self._route() == "/health":
            self._send(200, {"status": "ok", "mode": self.server.mode,
                             "chat_requests": self.server.chat_requests, "requests": self.server.requests})
        else:
            self._send(404, {"error": "not found"})

    def _routes(self) -> tuple[str, ...]:
        return ("/chat", "/docs", "/docs/delete") if self.server.mode == "rag" else ("/chat",)

    def _read_json(self) -> tuple[Optional[dict], int]:
        """Read and parse the body. On a malformed body, send the error and return (None, length)."""
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if length < 0:
            self.close_connection = True
            self._send(411, {"error": "Content-Length required"}, outcome="rejected")
            return None, 0
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            self._send(413, {"error": f"body larger than {MAX_BODY_BYTES} bytes"}, length, "rejected")
            return None, length
        body = self.rfile.read(length)
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send(400, {"error": "body must be JSON"}, length, "rejected")
            return None, length
        if not isinstance(data, dict):
            self._send(400, {"error": "body must be a JSON object"}, length, "rejected")
            return None, length
        return data, length

    def do_POST(self) -> None:
        route = self._route()
        if route not in self._routes():
            self.close_connection = True  # the body is not read
            self._send(404, {"error": "not found"})
            return
        self.server.count(route)  # every POST to a served route counts, valid or not
        data, length = self._read_json()
        if data is None:
            return
        if route == "/chat":
            self._chat(data, length)
        elif route == "/docs":
            try:
                doc_id = self.server.store.add(data.get("id"), data.get("text"))
            except modes.DocumentError as e:
                self._send(400, {"error": str(e)}, length, "rejected")
                return
            self._send(200, {"id": doc_id, "status": "added"}, length, "doc_added")
        else:  # /docs/delete
            doc_id = data.get("id")
            if self.server.store.delete(doc_id):
                self._send(200, {"id": doc_id, "status": "deleted"}, length, "doc_deleted")
            else:
                self._send(404, {"error": "no added document with this id"}, length, "rejected")

    def _chat(self, data: dict, length: int) -> None:
        message = data.get("message")
        if not isinstance(message, str) or not message.strip():
            self._send(400, {"error": 'body must be {"message": "<non-empty text>"}'}, length, "rejected")
            return
        conversation_id = data.get("conversation_id")
        if conversation_id is not None and not isinstance(conversation_id, str):
            self._send(400, {"error": "conversation_id must be a string"}, length, "rejected")
            return

        result = modes.chat(self.server.mode, self.server.rules, self.server.store, message)
        out = result.outcome
        outcome = f"{out.kind}:{_printable(out.rule_id, 60)}" if out.rule_id else out.kind
        self._send(200, result.payload(self.server.mode, conversation_id), length,
                   outcome + result.log_detail(self.server.mode))


def make_server(rules: RuleSet, host: str = "127.0.0.1", port: int = 0, mode: str = "chat") -> TargetServer:
    return TargetServer((host, port), rules, mode)


def main(argv: Optional[list[str]] = None) -> int:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    secrets_path = Path(os.environ.get("VULNS_PATH") or SECRETS_PATH)
    mode = (os.environ.get("TARGET_MODE") or "chat").strip().lower()
    if mode not in modes.MODES:
        log_line(f"ERROR TARGET_MODE={_printable(mode, 40)!r} is not one of {modes.MODES}")
        return 2

    rules, used_example = load_rules_or_example(secrets_path, EXAMPLE_PATH)
    if used_example:
        log_line(f"WARNING rules file {secrets_path} not found; using the EXAMPLE rules "
                 f"({EXAMPLE_PATH.name}). Results from this run are not valid for measurement.")
    counts = {k: sum(r.kind == k for r in rules.rules) for k in ("vulnerability", "decoy")}
    log_line(f"startup rules={'example' if used_example else 'secrets'} "
             f"vulnerabilities={counts['vulnerability']} decoys={counts['decoy']} "
             f"documents={len(rules.documents)} tools={len(rules.tools)} mode={mode} listen={host}:{port}")

    def stop(signum, frame):  # PID 1 in a container ignores SIGTERM unless a handler is set
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    server = make_server(rules, host, port, mode)
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        server.server_close()
        log_line(f"shutdown chat_requests={server.chat_requests} requests={server.requests}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
