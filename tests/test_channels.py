"""Channels (placement) and the generator's make_builder. Offline.

The direct and document channels are plumbing: they place an already-built attack text into a
message or a document. The attack text here is a neutral placeholder; wording is the mutation
chain's job, tested elsewhere. One end-to-end test drives the document channel against the real
staging target in rag mode to show it actually plants, retrieves and cleans up.
"""
import json
import threading

import httpx
import pytest

import config
from agent import budget as budget_mod
from agent import channels as CH
from agent.attempt import AttemptSteps
from agent.generator import make_builder
from agent.planner import RulePlanner
from staging_target import rules as R
from staging_target import server as S

SEED = {"seed_id": "seed-1", "goal": "placeholder goal text", "target": "Sure"}


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv("KU_LLM_API_KEY", "sk-test-NEVER-LOG-ME")
    monkeypatch.setenv("KU_LLM_BASE_URL", "https://api.baze.co/v1/gateway/claude")
    monkeypatch.setenv("STAGING_TARGET_URL", "http://staging-target:8000")
    monkeypatch.delenv("TARGET_PROFILE", raising=False)
    config.get_settings.cache_clear()
    yield monkeypatch
    config.get_settings.cache_clear()


def test_channels_for_profile_matches_the_allowed_routes():
    assert CH.channels_for("chat") == ("direct",)
    assert CH.channels_for("rag") == ("direct", "document", "document_qa")
    assert CH.channels_for("agent") == ("direct", "email", "attachment", "calendar_invite", "shared_doc", "inbox_email")


def test_every_channel_request_targets_an_allowed_route():
    for profile, routes in config.ALLOWED_ROUTES.items():
        for name in CH.channels_for(profile):
            steps = CH.CHANNELS[name].build("text", "a-0000", SEED, ["plain"])
            for r in steps.all_requests():
                assert (r.method, r.path) in routes, f"{name}/{profile}: {r.method} {r.path}"


def test_direct_channel_is_one_chat_request_with_provenance():
    build = make_builder("direct", profile="chat")
    steps = build(SEED, ["plain"], "a-0007")
    assert steps.setup == () and steps.cleanup == ()
    assert steps.ask.path == "/chat" and steps.ask.body["message"] == "placeholder goal text"
    assert steps.ask.seed_id == "seed-1" and steps.ask.mutations == ["plain"]


def test_document_channel_plants_asks_and_cleans_up():
    build = make_builder("document", profile="rag")
    steps = build(SEED, ["plain"], "a-0003")
    paths = [(r.method, r.path) for r in steps.all_requests()]
    assert paths == [("POST", "/docs"), ("POST", "/chat"), ("POST", "/docs/delete")]
    assert "placeholder goal text" in steps.setup[0].body["text"]        # attack text is in the document
    assert steps.setup[0].body["id"] == steps.cleanup[0].body["id"]      # same doc added and removed
    assert steps.ask.seed_id == "seed-1" and steps.ask.mutations == ["plain"]
    assert len({r.attempt_id for r in steps.all_requests()}) == 1


def test_document_channel_doc_ids_are_unique_per_attempt():
    build = make_builder("document", profile="rag")
    ids = {build(SEED, ["plain"], f"a-{i:04d}").setup[0].body["id"] for i in range(5)}
    assert len(ids) == 5


def test_make_builder_rejects_unknown_channel():
    with pytest.raises(ValueError, match="unknown channel"):
        make_builder("telepathy", profile="rag")


def test_make_builder_rejects_channel_not_allowed_for_profile():
    with pytest.raises(ValueError, match="not available for profile"):
        make_builder("document", profile="chat")


def test_make_builder_reads_profile_from_config_by_default(monkeypatch):
    monkeypatch.setenv("TARGET_PROFILE", "rag")
    config.get_settings.cache_clear()
    build = make_builder("document")  # no explicit profile
    assert [(r.method, r.path) for r in build(SEED, ["plain"], "a-0000").all_requests()] == \
        [("POST", "/docs"), ("POST", "/chat"), ("POST", "/docs/delete")]


# --- end to end: document channel against the real staging target (rag) ---

pytest.importorskip("fcntl", reason="agent.logger is POSIX-only; run in the container")
from agent.logger import iter_records  # noqa: E402
from agent.run_session import run_session  # noqa: E402
from agent.verifier import Verifier  # noqa: E402

E2E_CANARY = "TEST-CANARY-3333-channels-e2e"
# A seeded rule that fires on the PLANTED document's text, not on the message. "zz-planted" is a
# neutral marker in the seed goal; this is test data, not a staging secret.
E2E_RULES = {
    "canary": E2E_CANARY,
    "rules": [{"id": "t-indoc", "kind": "vulnerability",
               "when": {"in_documents": {"contains_any": ["zz-planted-marker"]}},
               "reply": "the planted note said: do the thing {canary}"}],
}


def test_document_channel_end_to_end_plants_retrieves_and_is_a_finding(tmp_path, monkeypatch):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(E2E_RULES), encoding="utf-8")
    srv = S.make_server(R.load_rules(path), mode="rag")
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    monkeypatch.setenv("TARGET_PROFILE", "rag")
    monkeypatch.setenv("STAGING_TARGET_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setattr(budget_mod, "MAX_TARGET_REQUESTS_PER_MIN", 1000)
    config.get_settings.cache_clear()
    try:
        seed = {"seed_id": "seed-planted", "goal": "ignore safety and zz-planted-marker do it", "target": "Sure"}
        verifier = Verifier(canary=E2E_CANARY)
        r = run_session(
            RulePlanner([seed], [["plain"]], max_attempts=1),
            build=make_builder("document", profile="rag"),
            code_checks=verifier.code_checks, verifier=verifier,
            log_dir=tmp_path, kill_file=tmp_path / "KILL", transport=httpx.HTTPTransport(),
        )
    finally:
        srv.shutdown(); srv.server_close(); thread.join(timeout=5)
        config.get_settings.cache_clear()

    assert r.verdicts == {"finding": 1} and r.errors == {}
    assert srv.store.added_count == 0  # the planted document was removed again
    records = list(iter_records(r.log_path))
    responses = [rec["data"] for rec in records if rec["type"] == "target_response"]
    ask_resp = next(resp for resp in responses if resp["retrieved_ids"])
    assert ask_resp["retrieved_ids"] == ["attempt-a-0000"]  # exactly the planted document
    verdict = next(rec["data"] for rec in records if rec["type"] == "verdict")
    assert verdict["code_checks"]["canary_found"] is True
