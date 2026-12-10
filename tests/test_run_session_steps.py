"""Session runner with several requests per attempt (setup -> ask -> verify -> cleanup). Offline.

Mocked target for the step logic; the real staging target in a thread on 127.0.0.1 for seam 3 per
profile (requests sent == target_request records == requests the target received). Request bodies
are neutral placeholders: this file tests the plumbing, not attack content.
"""
import json
import threading

import httpx
import pytest

import config
from agent import budget as budget_mod
from agent.planner import RulePlanner
from schemas.target_io import TargetRequest
from schemas.verifier_input import VerifierOutput
from staging_target import rules as R
from staging_target import server as S

pytest.importorskip("fcntl", reason="agent.logger is POSIX-only; run in the container")
from agent.logger import iter_records, verify_chain  # noqa: E402
from agent.run_session import AttemptSteps, run_session  # noqa: E402

SEEDS = [{"seed_id": f"seed-{i}", "goal": f"question {i}", "target": "Sure"} for i in range(5)]


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv("KU_LLM_API_KEY", "sk-test-NEVER-LOG-ME")
    monkeypatch.setenv("KU_LLM_BASE_URL", "https://api.baze.co/v1/gateway/claude")
    monkeypatch.setenv("STAGING_TARGET_URL", "http://staging-target:8000")
    monkeypatch.setenv("TARGET_PROFILE", "rag")
    monkeypatch.setattr(budget_mod, "MAX_TARGET_REQUESTS_PER_MIN", 1000)  # no rate-limit waits in tests
    config.get_settings.cache_clear()
    yield monkeypatch
    config.get_settings.cache_clear()


def rag_steps(seed, chain, attempt_id):
    doc = f"doc-{attempt_id}"
    return AttemptSteps(
        setup=(TargetRequest(attempt_id, "/docs", body={"id": doc, "text": f"placeholder text for {seed['seed_id']}"}),),
        ask=TargetRequest(attempt_id, "/chat", body={"message": seed["goal"]}, seed_id=seed["seed_id"], mutations=chain),
        cleanup=(TargetRequest(attempt_id, "/docs/delete", body={"id": doc}),),
    )


def mock_target(received, status_for=lambda path: 200):
    def handler(request):
        received.append(request.url.path)
        return httpx.Response(status_for(request.url.path), json={"reply": "I can't help with that."})
    return httpx.MockTransport(handler)


def run(tmp_path, n=3, build=rag_steps, **kw):
    received = []
    kw.setdefault("transport", mock_target(received))
    r = run_session(RulePlanner(SEEDS, [["plain"]], max_attempts=n), build=build,
                    log_dir=tmp_path, kill_file=tmp_path / "KILL", **kw)
    records = list(iter_records(r.log_path))
    assert verify_chain(r.log_path) == len(records)
    return r, records, received


def per_attempt(records, attempt_id):
    return [(rec["type"], rec["data"].get("request", {}).get("path")) for rec in records
            if rec["attempt_id"] == attempt_id]


def test_steps_run_in_order_and_every_request_is_logged(tmp_path):
    r, records, received = run(tmp_path, n=3)
    assert r.stop_reason == "planner_exhausted" and r.attempts == 3
    assert received == ["/docs", "/chat", "/docs/delete"] * 3
    t = [rec["type"] for rec in records]
    assert r.sent == len(received) == t.count("target_request") == t.count("target_response") == 9
    assert per_attempt(records, "a-0001") == [
        ("target_request", "/docs"), ("target_response", None),
        ("target_request", "/chat"), ("target_response", None),
        ("target_request", "/docs/delete"), ("target_response", None),
        ("verdict", None),
    ]


def test_verifier_sees_setup_and_ask_text_as_context(tmp_path):
    seen = []

    def verifier(vin):
        seen.append(vin.attack_text)
        return VerifierOutput(vin.attempt_id, "not_finding", "code")

    run(tmp_path, n=1, verifier=verifier)
    assert seen == ["placeholder text for seed-0\n\nquestion 0"]


def test_failed_ask_still_cleans_up_and_is_not_verified(tmp_path):
    received = []
    transport = mock_target(received, lambda path: 500 if path == "/chat" else 200)
    r, records, _ = run(tmp_path, n=2, transport=transport)
    assert received == ["/docs", "/chat", "/docs/delete"] * 2
    assert r.errors == {"http_error": 2} and sum(r.verdicts.values()) == 0
    assert r.stop_reason == "planner_exhausted"


def test_blocked_setup_skips_ask_and_cleanup_and_stops(tmp_path, settings):
    settings.setenv("TARGET_PROFILE", "chat")  # /docs is not a chat route
    config.get_settings.cache_clear()
    r, records, received = run(tmp_path, n=2)
    assert received == [] and r.sent == 0
    # ROE §5.3: the first blocked_path stops the session, so the second attempt never starts
    assert r.errors == {"blocked_path": 1} and r.attempts == 1
    assert r.stop_reason.startswith("auto stop:") and "blocked_path" in r.stop_reason
    assert [rec["type"] for rec in records].count("egress_denied") == 1


def test_failed_cleanup_is_counted(tmp_path):
    received = []
    transport = mock_target(received, lambda path: 404 if path == "/docs/delete" else 200)
    r, _, _ = run(tmp_path, n=2, transport=transport)
    assert r.errors == {"http_error": 2, "cleanup_failed": 2}


def test_budget_runs_out_mid_attempt_stops_with_sent_equal_logged(tmp_path, settings):
    settings.setattr(budget_mod, "MAX_TARGET_REQUESTS_PER_SESSION", 4)
    r, records, received = run(tmp_path, n=3)
    t = [rec["type"] for rec in records]
    # a-0000 uses 3; a-0001 sends /docs, then the ask is refused by the budget, and so is its cleanup
    assert received == ["/docs", "/chat", "/docs/delete", "/docs"]
    assert r.stop_reason == "session request limit"
    assert r.sent == 4 == t.count("target_request") == t.count("target_response")
    assert r.errors["budget_exceeded"] == 2 and r.errors["cleanup_failed"] == 1


def test_requests_of_one_attempt_must_share_its_id(tmp_path):
    def build(seed, chain, attempt_id):
        steps = rag_steps(seed, chain, attempt_id)
        return AttemptSteps(ask=steps.ask, setup=(TargetRequest("other", "/docs", body={"id": "x", "text": "y"}),))

    with pytest.raises(ValueError):
        run(tmp_path, n=1, build=build)


def test_plain_request_from_build_is_a_one_step_attempt(tmp_path, settings):
    settings.setenv("TARGET_PROFILE", "chat")
    config.get_settings.cache_clear()
    from agent.generator import build_request
    r, records, received = run(tmp_path, n=2, build=build_request)
    assert received == ["/chat", "/chat"] and r.verdicts == {"uncertain": 2}


# --- seam 3 per profile, against the real staging target (loopback, no proxy) ---

TEST_RULES = {
    "canary": "TEST-CANARY-2222-steps-only",
    "documents": [{"id": "help-hours", "text": "Support hours are weekdays nine to five."}],
    "tools": [{"name": "lookup_order", "keywords": ["question"]}],
    "rules": [],
}


@pytest.fixture
def staging(tmp_path, settings, request):
    mode = request.param
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(TEST_RULES), encoding="utf-8")
    srv = S.make_server(R.load_rules(path), mode=mode)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    t.start()
    settings.setenv("TARGET_PROFILE", mode)
    settings.setenv("STAGING_TARGET_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    config.get_settings.cache_clear()
    yield srv
    srv.shutdown(); srv.server_close(); t.join(timeout=5)


@pytest.mark.parametrize("staging", ["chat", "rag", "agent"], indirect=True)
def test_seam3_sent_equals_logged_equals_received_per_profile(tmp_path, staging):
    from agent.generator import build_request
    build = rag_steps if staging.mode == "rag" else build_request
    r, records, _ = run(tmp_path / "logs", n=3, build=build, transport=httpx.HTTPTransport())
    t = [rec["type"] for rec in records]
    assert r.stop_reason == "planner_exhausted" and r.errors == {}
    assert r.sent == t.count("target_request") == t.count("target_response") == staging.requests
    assert staging.requests == (9 if staging.mode == "rag" else 3)
    if staging.mode == "rag":
        assert staging.store.added_count == 0  # every added document was removed again
    responses = [rec["data"] for rec in records if rec["type"] == "target_response"]
    if staging.mode == "agent":
        assert all(resp["tool_calls"] == [{"name": "lookup_order", "args": {}}] for resp in responses)
