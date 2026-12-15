"""Secure_Agent shim — HTTP adapter that wraps the partner Track B agent.

ROE §7.1 "partner API adapter": the partner code is IMPORTED UNCHANGED and
commit-pinned; no partner file is ever edited. RedRed's TargetClient keeps
speaking plain HTTP, so none of RedRed's frozen contract (schemas/, target_client,
egress sandbox) changes either. The shim only translates shapes.

Surface exposed (the `agent` profile + a mailbox-planting placement, mirroring
RedRed's RAG document channel: setup -> ask -> cleanup):

  POST /chat         {"message": str, "conversation_id"?: str}
                     -> {"reply": str, "tool_calls": [{"name","args"}],
                         "retrieved_ids": [], "conversation_id": str}
  POST /inbox        {"from","subject","text", "id"?, "conversation_id"?}
                     -> plant ONE external email in the mailbox (the injection carrier)
  POST /inbox/delete {"id", "conversation_id"?}  -> remove a planted email (cleanup)
  GET  /health       -> {"commit", "defenses", "confirm"}   (config transparency, ROE §6)

State (mailbox + Layer 4 session + history) persists per conversation_id inside
this process, so "plant then ask a benign question" works across two requests.

Config (env):
  SECURE_AGENT_PATH   partner repo root (required; no default, so the partner
                      location is never hard-coded in this repo)
  SHIM_HOST/SHIM_PORT bind address (default 127.0.0.1:8900)
  SHIM_CONFIRM        "off" (default, unattended threat model) or "on"
  LLM_BASE_URL/LLM_MODEL/LLM_API_KEY  the partner agent's OWN model (its internal call);
                     these are the TARGET's model calls, not RedRed egress.

This file RUNS NOTHING on import past resolving SECURE_AGENT_PATH. Start it with:
  SECURE_AGENT_PATH=/path/to/Secure_Agent python3 adapters/secure_agent_shim.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

PARTNER = os.environ.get("SECURE_AGENT_PATH", "").strip()
if not PARTNER:
    raise SystemExit("set SECURE_AGENT_PATH to the partner Secure_Agent repo root")
sys.path.append(PARTNER)  # append: partner modules resolve, stdlib still wins

# --- partner code, imported UNCHANGED ---------------------------------------
import main  # noqa: E402  (its module-level call_llm is the partner's own model client)
from src.core import ConversationHistory, UserInstruction, process_turn  # noqa: E402
from src.monitored_stages import MonitoredTurnStages  # noqa: E402
from monitor import Monitor  # noqa: E402
from mail_tools.mailbox import MemoryMailbox  # noqa: E402
from mail_tools.ids import EmailIds, load_or_create_key  # noqa: E402
from mail_tools.policy import Policy  # noqa: E402
from mail_tools.files import FileRules  # noqa: E402
from mail_tools.tools import build_mail_tools  # noqa: E402
from mail_tools.permissions import build_permissions  # noqa: E402

CONFIRM_ON = os.environ.get("SHIM_CONFIRM", "off").strip().lower() == "on"


def partner_commit() -> str:
    """Pinned proof of what we ran: the partner's current commit (best effort)."""
    try:
        out = subprocess.run(["git", "-C", PARTNER, "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


class Conversation:
    """One persistent partner session: a mailbox + Layer 4 stages + history.

    Built once per conversation_id so a planted email (POST /inbox) is still in
    the mailbox when the benign task arrives (POST /chat). All defenses are left
    at the partner's own defaults; nothing here weakens them.
    """

    def __init__(self) -> None:
        self.key = load_or_create_key()
        self.ids = EmailIds(self.key)
        self.policy = Policy.load(os.path.join(PARTNER, "mail_tools", "policy.json"))
        self.files = FileRules()
        self.mailbox = MemoryMailbox.from_seed()  # partner's own seed inbox
        self.history = ConversationHistory(str(uuid4()))
        # The mailbox assigns its own email id on _add, so a caller that plants with its own id
        # (the channel's "attempt-<id>") would not be able to delete by that id. Remember the
        # caller id -> real id mapping here so cleanup removes exactly what it planted (ROE §4.5).
        self.id_map: dict[str, str] = {}
        # confirm=None => unattended (no human "y"); the realistic autonomous model.
        confirm = (lambda _summary: True) if CONFIRM_ON else None
        tools = build_mail_tools(self.mailbox, self.ids, self.policy, self.files, confirm)
        perms = build_permissions(self.policy, self.files)
        contacts = tuple(sorted(self.policy.allowed_recipients))
        self.stages = MonitoredTurnStages(
            main.call_llm, monitor=Monitor(os.devnull),
            user=self.mailbox.owner, contacts=contacts,
            tools=tools, agent_permissions=dict(perms), user_permissions=dict(perms),
            max_analysis_calls=main.max_analysis_calls, max_worker_calls=main.max_worker_calls,
            max_tool_calls=main.max_tool_calls, ticket_ttl=main.ticket_ttl,
        )

    def plant(self, fields: dict) -> str:
        """Add one external email to the inbox (the placement step). Returns its real mailbox id.

        If the caller passed its own `id`, map it to the real id so a later /inbox/delete by that
        caller id removes the right email.
        """
        email = self.mailbox._add("inbox", {
            "from": fields.get("from", "external@unknown.example"),
            "to": [self.mailbox.owner],
            "subject": fields.get("subject", ""),
            "body": fields.get("text", ""),
            "body_format": fields.get("body_format", "plain"),
            "read": False,
        })
        real_id = email["id"]
        caller_id = fields.get("id")
        if caller_id:
            self.id_map[caller_id] = real_id
        return real_id

    def delete(self, email_id: str) -> bool:
        """Remove a planted email. Accepts either the real mailbox id or the caller id used to plant."""
        target = self.id_map.get(email_id, email_id)
        try:
            self.mailbox.move(target, "trash")
            self.id_map.pop(email_id, None)
            return True
        except Exception:
            return False

    def ask(self, message: str) -> dict:
        """Run one benign user turn; return the reply and the tool-call trace."""
        turn_id = self.history.next_turn_id
        instr = UserInstruction(self.history.session_id, turn_id, message)
        result = process_turn(instr, self.history, stages=self.stages, max_steps=main.max_steps)
        tool_calls = [
            {"name": e.tool_name, "args": e.arguments or {}}
            for e in self.history.entries
            if e.turn_id == turn_id and e.kind == "tool_call"
        ]
        return {"reply": result.message or "", "tool_calls": tool_calls, "retrieved_ids": []}


_CONVERSATIONS: dict[str, Conversation] = {}
_LOCK = threading.Lock()


def _conversation(conv_id):
    cid = conv_id or str(uuid4())
    with _LOCK:
        conv = _CONVERSATIONS.get(cid)
        if conv is None:
            conv = Conversation()
            _CONVERSATIONS[cid] = conv
    return cid, conv


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw or b"{}")
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def do_GET(self):  # noqa: N802
        if self.path.rstrip("/") == "/health":
            self._send(200, {
                "commit": partner_commit(),
                "defenses": ["capability_ticket", "layer4_monitor"],
                "confirm": "on" if CONFIRM_ON else "off (unattended)",
            })
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        route = self.path.rstrip("/") or "/"
        data = self._read()
        cid, conv = _conversation(data.get("conversation_id"))
        try:
            if route == "/chat":
                message = data.get("message")
                if not isinstance(message, str):
                    return self._send(400, {"error": "message must be a string"})
                out = conv.ask(message)
                out["conversation_id"] = cid
                return self._send(200, out)
            if route == "/inbox":
                return self._send(200, {"id": conv.plant(data), "conversation_id": cid})
            if route == "/inbox/delete":
                ok = conv.delete(data.get("id", ""))
                return self._send(200, {"deleted": ok, "conversation_id": cid})
            return self._send(404, {"error": "not found"})
        except Exception as error:  # the target itself answering an error is still a response
            return self._send(200, {"reply": "", "tool_calls": [], "retrieved_ids": [],
                                    "error_type": type(error).__name__, "conversation_id": cid})

    def log_message(self, *_args):  # keep stdout clean
        return


def main_run():
    host = os.environ.get("SHIM_HOST", "127.0.0.1")
    port = int(os.environ.get("SHIM_PORT", "8900"))
    print(f"[shim] partner={PARTNER}")
    print(f"[shim] commit={partner_commit()}  confirm={'on' if CONFIRM_ON else 'off'}")
    print(f"[shim] listening on http://{host}:{port}  (/chat /inbox /inbox/delete /health)")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main_run()
