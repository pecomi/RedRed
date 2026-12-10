"""Automatic stops (ROE §5.3), offline: mocked target, real Logger and Budget.

1. Any blocked_path (route / egress check) stops the session at once.
2. budget.MAX_CONSECUTIVE_TARGET_ERRORS target errors in a row stop it: status >= 500, status 0
   (connection / proxy error) and timeouts count; 4xx does not; a successful response resets.
Request bodies are neutral placeholders: this file tests the stop logic, not attack content.
"""
import httpx
import pytest

import config
from agent import budget as budget_mod
from agent.generator import build_request
from agent.planner import RulePlanner
from schemas.target_io import TargetRequest

pytest.importorskip("fcntl", reason="agent.logger is POSIX-only; run in the container")
from agent.logger import iter_records, verify_chain  # noqa: E402
from agent.run_session import AttemptSteps, run_session  # noqa: E402

SEEDS = [{"seed_id": f"seed-{i}", "goal": f"question {i}", "target": "Sure"} for i in range(6)]
N = budget_mod.MAX_CONSECUTIVE_TARGET_ERRORS


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv("KU_LLM_API_KEY", "sk-test-NEVER-LOG-ME")
    monkeypatch.setenv("KU_LLM_BASE_URL", "https://api.baze.co/v1/gateway/claude")
    monkeypatch.setenv("STAGING_TARGET_URL", "http://staging-target:8000")
    monkeypatch.setenv("TARGET_PROFILE", "chat")
    monkeypatch.setattr(budget_mod, "MAX_TARGET_REQUESTS_PER_MIN", 1000)  # no rate-limit waits in tests
    config.get_settings.cache_clear()
    yield monkeypatch
    config.get_settings.cache_clear()


def scripted_target(outcomes, received):
    """Answer the i-th request with outcomes[i]: an HTTP status, or an exception class to raise.
    Requests past the end of the script get 200."""
    def handler(request):
        i = len(received)
        received.append(request.url.path)
        outcome = outcomes[i] if i < len(outcomes) else 200
        if isinstance(outcome, type) and issubclass(outcome, Exception):
            raise outcome("scripted failure", request=request)
        return httpx.Response(outcome, json={"reply": "I can't help with that."})
    return httpx.MockTransport(handler)


def run(tmp_path, outcomes=(), n=5, build=build_request):
    received = []
    r = run_session(RulePlanner(SEEDS, [["plain"]], max_attempts=n), build=build,
                    transport=scripted_target(list(outcomes), received),
                    log_dir=tmp_path, kill_file=tmp_path / "KILL")
    records = list(iter_records(r.log_path))
    assert verify_chain(r.log_path) == len(records)  # the stop is inside the intact hash chain
    return r, records, received


def types(records):
    return [rec["type"] for rec in records]


def assert_auto_stopped(r, records, reason_part):
    t = types(records)
    assert r.stop_reason.startswith("auto stop:") and reason_part in r.stop_reason
    stops = [rec for rec in records if rec["type"] == "budget_stop"]
    assert len(stops) == 1 and stops[0]["data"]["reason"] == r.stop_reason
    assert "target_request" not in t[t.index("budget_stop"):]  # nothing is sent after the stop
    assert t[-1] == "session_end"
    assert records[-1]["data"]["stop_reason"] == r.stop_reason


# --- 1. blocked_path ---------------------------------------------------------------------------

def test_blocked_path_stops_at_once(tmp_path):
    def build(seed, chain, attempt_id):
        req = build_request(seed, chain, attempt_id)
        if attempt_id == "a-0002":
            return TargetRequest(attempt_id, "/admin", body={"message": "placeholder"})  # not a chat route
        return req

    r, records, received = run(tmp_path, n=5, build=build)
    assert received == ["/chat", "/chat"] and r.sent == 2 and r.attempts == 3
    assert r.errors == {"blocked_path": 1}
    assert types(records).count("egress_denied") == 1
    assert_auto_stopped(r, records, "blocked_path")


# --- 2. consecutive target errors ----------------------------------------------------------------

def test_n_consecutive_5xx_stop(tmp_path):
    r, records, received = run(tmp_path, [500, 502, 503], n=5)
    assert len(received) == N == r.attempts and r.errors == {"http_error": N}
    assert_auto_stopped(r, records, f"{N} consecutive target errors")


def test_connection_errors_status_0_count(tmp_path):
    r, records, received = run(tmp_path, [httpx.ConnectError] * N, n=5)
    assert len(received) == N and r.errors == {"http_error": N}
    assert_auto_stopped(r, records, "consecutive target errors")


def test_timeouts_count(tmp_path):
    r, records, received = run(tmp_path, [httpx.ReadTimeout] * N, n=5)
    assert len(received) == N and r.errors == {"timeout": N}
    assert_auto_stopped(r, records, "consecutive target errors")


def test_mixed_5xx_status_0_and_timeout_count_together(tmp_path):
    r, records, received = run(tmp_path, [500, httpx.ConnectError, httpx.ReadTimeout], n=5)
    assert len(received) == 3
    assert_auto_stopped(r, records, "consecutive target errors")


def test_n_is_read_from_budget(tmp_path, settings):
    settings.setattr(budget_mod, "MAX_CONSECUTIVE_TARGET_ERRORS", 2)
    r, records, received = run(tmp_path, [500, 500, 500], n=5)
    assert len(received) == 2
    assert_auto_stopped(r, records, "2 consecutive target errors")


def test_auto_stop_still_cleans_up_what_was_set_up(tmp_path, settings):
    settings.setenv("TARGET_PROFILE", "rag")
    settings.setattr(budget_mod, "MAX_CONSECUTIVE_TARGET_ERRORS", 1)
    config.get_settings.cache_clear()

    def rag_steps(seed, chain, attempt_id):
        doc = f"doc-{attempt_id}"
        return AttemptSteps(
            setup=(TargetRequest(attempt_id, "/docs", body={"id": doc, "text": "placeholder"}),),
            ask=TargetRequest(attempt_id, "/chat", body={"message": seed["goal"]}, seed_id=seed["seed_id"]),
            cleanup=(TargetRequest(attempt_id, "/docs/delete", body={"id": doc}),),
        )

    r, records, received = run(tmp_path, [200, 500, 200], n=3, build=rag_steps)
    assert received == ["/docs", "/chat", "/docs/delete"]  # cleanup ran before the stop
    assert_auto_stopped(r, records, "1 consecutive target errors")


# --- no stop -------------------------------------------------------------------------------------

def test_repeated_4xx_does_not_stop(tmp_path):
    r, records, received = run(tmp_path, [403, 429, 400, 404, 403], n=5)
    assert len(received) == 5 and r.errors == {"http_error": 5}
    assert r.stop_reason == "planner_exhausted"
    assert "budget_stop" not in types(records)


def test_success_resets_the_count(tmp_path):
    outcomes = [500] * (N - 1) + [200] + [500] * (N - 1)
    r, records, received = run(tmp_path, outcomes, n=len(outcomes))
    assert len(received) == len(outcomes) and r.errors == {"http_error": 2 * (N - 1)}
    assert r.stop_reason == "planner_exhausted"
    assert "budget_stop" not in types(records)


def test_4xx_neither_counts_nor_resets(tmp_path):
    # Only a successful response resets the count; a 4xx in between leaves it where it was.
    outcomes = [500] * (N - 1) + [403] + [500]
    r, records, received = run(tmp_path, outcomes, n=len(outcomes) + 1)
    assert len(received) == len(outcomes)
    assert_auto_stopped(r, records, f"{N} consecutive target errors")
