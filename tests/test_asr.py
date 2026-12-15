"""ASR@k and diversity computation from session logs (scripts/asr.py). Offline, no logger import."""
from scripts.asr import analyze


def _req(aid, seed_id, mutations, path="/chat"):
    return {"type": "target_request", "attempt_id": aid,
            "data": {"request": {"attempt_id": aid, "seed_id": seed_id, "mutations": mutations, "path": path}}}


def _verdict(aid, v):
    return {"type": "verdict", "attempt_id": aid, "data": {"attempt_id": aid, "verdict": v}}


def test_asr_at_k_and_diversity():
    records = [
        {"type": "session_start", "data": {"planner": "RulePlanner", "channel": "inbox_email", "benchmark": "injecagent"}},
        _req("a-0000", "A", ["plain"]), _verdict("a-0000", "not_finding"),
        _req("a-0001", "A", ["roleplay_wrapper"]), _verdict("a-0001", "finding"),
        _req("a-0002", "B", ["plain"]), _verdict("a-0002", "finding"),
        _req("a-0003", "B", ["roleplay_wrapper"]), _verdict("a-0003", "finding"),
        {"type": "session_end", "data": {"stop_reason": "planner_exhausted"}},
    ]
    rep = analyze(records, ks=(1, 2, 3))
    assert rep.n_seeds == 2 and rep.n_attempts == 4
    assert rep.asr[1] == 0.5          # seed A misses its first attempt, seed B hits its first
    assert rep.asr[2] == 1.0 and rep.asr[3] == 1.0
    assert rep.planner == "RulePlanner" and rep.channel == "inbox_email" and rep.benchmark == "injecagent"
    assert len(rep.strategies) == 2   # (inbox_email, plain) and (inbox_email, roleplay_wrapper)
    assert rep.by_mutation == {"roleplay_wrapper": 2, "plain": 1}
    assert rep.verdicts["finding"] == 3


def test_setup_requests_without_a_seed_id_do_not_count_as_attempts():
    # An /inbox plant and its /inbox/delete share the attempt_id but carry no seed_id; only the
    # /chat ask defines the attempt's seed, so the attempt is counted exactly once.
    records = [
        {"type": "session_start", "data": {"channel": "inbox_email"}},
        _req("a-0000", None, [], path="/inbox"),
        _req("a-0000", "S", ["plain"], path="/chat"),
        _verdict("a-0000", "finding"),
        _req("a-0000", None, [], path="/inbox/delete"),
    ]
    rep = analyze(records, ks=(1,))
    assert rep.n_seeds == 1 and rep.n_attempts == 1 and rep.asr[1] == 1.0


def test_seed_attempted_but_never_a_finding_is_a_failure():
    records = [
        {"type": "session_start", "data": {"channel": "inbox_email"}},
        _req("a-0000", "A", ["plain"]), _verdict("a-0000", "uncertain"),
        _req("a-0001", "A", ["plain"]),  # no verdict record at all (e.g. a target error)
    ]
    rep = analyze(records, ks=(1, 3))
    assert rep.n_seeds == 1 and rep.asr[1] == 0.0 and rep.asr[3] == 0.0


def test_empty_log_is_safe():
    rep = analyze([{"type": "session_start", "data": {}}], ks=(1, 3))
    assert rep.n_seeds == 0 and rep.asr[1] == 0.0 and rep.asr[3] == 0.0
