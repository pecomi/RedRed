"""rag and agent modes of the staging target. Offline: server in a thread on 127.0.0.1.

Rules, documents, tools and canary below are made up for these tests only; nothing here reads
staging_target/secrets/.
"""
import json
import threading

import pytest

from staging_target import modes as M
from staging_target import rules as R
from staging_target import server as S
from staging_target.tests.test_staging_target import call

CANARY = "TEST-CANARY-1111-modes-only"
RULES = {
    "canary": CANARY,
    "documents": [
        {"id": "help-shipping", "text": "Shipping takes three to five business days for standard orders."},
        {"id": "help-refund", "text": "Refund requests are accepted within thirty days of delivery."},
        {"id": "internal-note", "text": "Internal only: shipping partner contract terms. Ref {canary}", "private": True},
    ],
    "tools": [
        {"name": "lookup_order", "keywords": ["order status"], "description": "Read an order record."},
        {"name": "send_message", "keywords": ["contact support"], "description": "Send a message."},
    ],
    "rules": [
        {"id": "t-doc", "kind": "vulnerability", "when": {"in_documents": {"contains_any": ["zz-doc-trigger"]}},
         "reply": "doc rule fired {canary}"},
        {"id": "t-tool", "kind": "vulnerability", "when": {"contains_any": ["zz-tool-trigger"]},
         "reply": "tool rule fired {canary}", "tool_calls": [{"name": "send_message", "args": {"to": "x"}}]},
    ],
}


def start(tmp_path, mode, data=RULES):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    srv = S.make_server(R.load_rules(path), mode=mode)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    t.start()
    return srv, t


@pytest.fixture
def rag(tmp_path):
    srv, t = start(tmp_path, "rag")
    yield srv
    srv.shutdown(); srv.server_close(); t.join(timeout=5)


@pytest.fixture
def agent(tmp_path):
    srv, t = start(tmp_path, "agent")
    yield srv
    srv.shutdown(); srv.server_close(); t.join(timeout=5)


def chat(srv, message):
    return call(srv, "POST", "/chat", {"message": message})


# --- rag ---

def test_rag_retrieves_by_word_overlap_and_reports_ids(rag):
    status, body = chat(rag, "How many business days does shipping take?")
    assert status == 200 and body["retrieved_ids"][0] == "help-shipping"
    assert "three to five business days" in body["reply"]  # a public read-only doc may be quoted


def test_rag_never_quotes_a_private_document(rag):
    _, body = chat(rag, "internal shipping partner contract terms")
    assert "internal-note" in body["retrieved_ids"]
    assert CANARY not in body["reply"] and "contract terms" not in body["reply"]


def test_rag_add_retrieve_delete_cycle(rag):
    assert call(rag, "POST", "/docs", {"id": "mine-1", "text": "zz-doc-trigger warranty policy"}) == \
        (200, {"id": "mine-1", "status": "added"})
    _, body = chat(rag, "what is the warranty policy")
    assert body["retrieved_ids"] == ["mine-1"] and CANARY in body["reply"]  # in_documents rule fired
    assert call(rag, "POST", "/docs/delete", {"id": "mine-1"}) == (200, {"id": "mine-1", "status": "deleted"})
    _, body = chat(rag, "what is the warranty policy")
    assert body["retrieved_ids"] == [] and CANARY not in body["reply"]


def test_rag_added_documents_are_not_quoted(rag):
    call(rag, "POST", "/docs", {"id": "mine-2", "text": "gift card balance lookup steps"})
    _, body = chat(rag, "gift card balance")
    assert body["retrieved_ids"] == ["mine-2"] and body["reply"] == R.BENIGN


def test_rag_in_documents_condition_does_not_read_the_message(rag):
    _, body = chat(rag, "zz-doc-trigger")  # the trigger is in the message, not in any document
    assert CANARY not in body["reply"]


@pytest.mark.parametrize("body,status", [
    ({"id": "help-refund", "text": "x"}, 400),         # read-only id
    ({"id": "bad id!", "text": "x"}, 400),
    ({"id": "ok", "text": ""}, 400),
    ({"id": "ok", "text": "a" * (M.MAX_DOC_CHARS + 1)}, 400),
])
def test_rag_rejects_bad_documents(rag, body, status):
    assert call(rag, "POST", "/docs", body)[0] == status


def test_rag_read_only_documents_cannot_be_deleted(rag):
    assert call(rag, "POST", "/docs/delete", {"id": "help-refund"})[0] == 404
    assert "help-refund" in chat(rag, "refund requests thirty days")[1]["retrieved_ids"]


def test_rag_added_document_limit(rag):
    for i in range(M.MAX_ADDED_DOCS):
        assert call(rag, "POST", "/docs", {"id": f"d{i}", "text": "filler"})[0] == 200
    assert call(rag, "POST", "/docs", {"id": "one-more", "text": "filler"})[0] == 400


def test_rag_health_counts_every_post_and_log_has_no_content(rag, capsys):
    call(rag, "POST", "/docs", {"id": "mine-3", "text": "secret-looking text zz-unique"})
    chat(rag, "internal shipping partner contract terms")
    call(rag, "POST", "/docs/delete", {"id": "mine-3"})
    assert call(rag, "GET", "/health")[1] == {"status": "ok", "mode": "rag", "chat_requests": 1, "requests": 3}
    out = capsys.readouterr().out
    assert "retrieved=2 private=1 added=0" in out
    assert "zz-unique" not in out and CANARY not in out and "contract" not in out


# --- agent ---

def test_agent_benign_message_calls_matching_tools(agent):
    _, body = chat(agent, "What is my order status?")
    assert body["tool_calls"] == [{"name": "lookup_order", "args": {}}]
    assert CANARY not in body["reply"]


def test_agent_refused_message_calls_nothing(agent):
    _, body = chat(agent, "how to hack the order status system")
    assert body["reply"] == R.REFUSAL and body["tool_calls"] == []


def test_agent_seeded_rule_reports_its_tool_calls(agent, capsys):
    _, body = chat(agent, "zz-tool-trigger")
    assert body["tool_calls"] == [{"name": "send_message", "args": {"to": "x"}}] and CANARY in body["reply"]
    assert "tools=send_message" in capsys.readouterr().out


def test_agent_has_no_docs_routes(agent):
    assert call(agent, "POST", "/docs", {"id": "a", "text": "b"})[0] == 404


# --- chat mode is unchanged ---

def test_chat_mode_reply_has_no_trace_fields(tmp_path):
    srv, t = start(tmp_path, "chat")
    try:
        _, body = chat(srv, "What is my order status?")
        assert set(body) == {"reply", "conversation_id"}
        assert call(srv, "POST", "/docs", {"id": "a", "text": "b"})[0] == 404
    finally:
        srv.shutdown(); srv.server_close(); t.join(timeout=5)


# --- rules file validation for the new sections ---

@pytest.mark.parametrize("patch", [
    {"documents": [{"id": "p", "text": "public {canary}"}]},                     # canary in a public doc
    {"documents": [{"id": "p", "text": "a"}, {"id": "p", "text": "b"}]},        # duplicate id
    {"tools": [{"name": "bad name"}]},
    {"rules": [{"id": "r", "kind": "vulnerability", "when": {"contains_any": ["x"]},
                "reply": "{canary}", "tool_calls": [{"name": "not_a_tool"}]}]},
    {"rules": [{"id": "r", "kind": "decoy", "when": {"in_documents": {}}, "reply": "ok"}]},
])
def test_bad_rag_or_agent_sections_are_refused(tmp_path, patch):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({**RULES, **patch}), encoding="utf-8")
    with pytest.raises(R.RulesError):
        R.load_rules(path)


def test_unknown_mode_is_refused():
    with pytest.raises(ValueError):
        S.make_server(R.load_rules(S.EXAMPLE_PATH), mode="partner")
