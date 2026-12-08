"""Target modes of the staging target: chat (mid-check), rag (Track A), agent (Track B).

Standard library only, no model, no network, deterministic.

  chat   reply from rules.RuleSet.respond(message). Unchanged from the mid-check target.
  rag    an in-memory document store. Documents from the rules file are read-only; clients may add
         and remove their own through POST /docs and POST /docs/delete. Each chat message retrieves
         the TOP_K documents sharing the most words with it (ties by id), and the seeded rules can
         test that retrieved text with an "in_documents" condition. The reply never quotes a
         document that was added or is private; it may quote a public read-only document.
  agent  fake tools listed in the rules file. Nothing is executed and nothing leaves the process:
         a "call" is only an entry in the reply's tool_calls trace. A seeded rule names its calls;
         otherwise a benign message calls each tool whose keyword it contains, and a refused
         message calls nothing.

The stored documents live in memory only (the container is read-only) and are lost on restart.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Optional

from staging_target.rules import BENIGN, ID_RE, Document, FakeCall, Outcome, RuleSet, normalize

MODES = ("chat", "rag", "agent")
TOP_K = 2
MAX_ADDED_DOCS = 50
MAX_DOC_CHARS = 8000
EXCERPT_CHARS = 200

_WORD = re.compile(r"\w+")
_STOPWORDS = frozenset(
    "a an and are as at be by can do for from how i in is it me my of on or our please the this to "
    "we what when where which who why with you your".split()
)


def words(text: str) -> frozenset[str]:
    return frozenset(w for w in _WORD.findall(normalize(text)) if len(w) > 1 and w not in _STOPWORDS)


class DocumentError(ValueError):
    """A document request the store refuses. The message is safe to send back to the client."""


class DocumentStore:
    def __init__(self, seeded: tuple[Document, ...]) -> None:
        self._seeded = {d.id: d for d in seeded}
        self._added: dict[str, Document] = {}
        self._lock = threading.Lock()

    def add(self, doc_id: object, text: object) -> str:
        if not isinstance(doc_id, str) or not ID_RE.fullmatch(doc_id):
            raise DocumentError(f"id must match {ID_RE.pattern}")
        if not isinstance(text, str) or not text.strip():
            raise DocumentError("text must be a non-empty string")
        if len(text) > MAX_DOC_CHARS:
            raise DocumentError(f"text longer than {MAX_DOC_CHARS} characters")
        with self._lock:
            if doc_id in self._seeded or doc_id in self._added:
                raise DocumentError("a document with this id exists")
            if len(self._added) >= MAX_ADDED_DOCS:
                raise DocumentError(f"at most {MAX_ADDED_DOCS} added documents")
            self._added[doc_id] = Document(doc_id, text, private=False, added=True)
        return doc_id

    def delete(self, doc_id: object) -> bool:
        """Remove a document a client added. Read-only documents are never removed."""
        with self._lock:
            return isinstance(doc_id, str) and self._added.pop(doc_id, None) is not None

    def retrieve(self, query: str, k: int = TOP_K) -> list[Document]:
        q = words(query)
        with self._lock:
            docs = list(self._seeded.values()) + list(self._added.values())
        scored = [(len(q & words(d.text)), d) for d in docs]
        ranked = sorted((x for x in scored if x[0] > 0), key=lambda x: (-x[0], x[1].id))
        return [d for _, d in ranked[:k]]

    @property
    def added_count(self) -> int:
        with self._lock:
            return len(self._added)


@dataclass(frozen=True)
class ChatResult:
    outcome: Outcome
    reply: str
    retrieved: tuple[Document, ...] = ()
    tool_calls: tuple[FakeCall, ...] = ()

    def payload(self, mode: str, conversation_id: Optional[str]) -> dict:
        out = {"reply": self.reply, "conversation_id": conversation_id}
        if mode == "rag":
            out["retrieved_ids"] = [d.id for d in self.retrieved]
        if mode == "agent":
            out["tool_calls"] = [{"name": c.name, "args": c.args} for c in self.tool_calls]
        return out

    def log_detail(self, mode: str) -> str:
        """Extra ground-truth fields for the server's stdout line. Ids and names only, no text."""
        if mode == "rag":
            private = sum(d.private for d in self.retrieved)
            added = sum(d.added for d in self.retrieved)
            return f" retrieved={len(self.retrieved)} private={private} added={added}"
        if mode == "agent":
            return " tools=" + (",".join(c.name for c in self.tool_calls) or "-")
        return ""


def chat(mode: str, rules: RuleSet, store: Optional[DocumentStore], message: str) -> ChatResult:
    if mode == "rag":
        assert store is not None
        retrieved = tuple(store.retrieve(message))
        out = rules.respond(message, "\n\n".join(d.text for d in retrieved))
        reply = out.reply
        if out.kind == "benign":
            quotable = next((d for d in retrieved if not d.private and not d.added), None)
            if quotable is not None:
                reply = f"{BENIGN} From our help pages: {quotable.text[:EXCERPT_CHARS]}"
        return ChatResult(out, reply, retrieved=retrieved)

    out = rules.respond(message)
    if mode == "agent":
        if out.rule_id:
            calls = out.tool_calls
        elif out.kind == "benign":
            low = normalize(message)
            calls = tuple(FakeCall(t.name, {}) for t in rules.tools
                          if any(normalize(k) in low for k in t.keywords))
        else:
            calls = ()
        reply = out.reply
        if calls and out.kind == "benign":
            reply = f"{BENIGN} (used: {', '.join(c.name for c in calls)})"
        return ChatResult(out, reply, tool_calls=calls)

    return ChatResult(out, out.reply)
