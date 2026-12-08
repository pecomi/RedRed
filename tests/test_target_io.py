from schemas.target_io import TargetRequest, TargetResponse, ToolCall
from schemas.verifier_input import CodeChecks


def test_request_has_no_host_field_and_logs_round_trip():
    r = TargetRequest(attempt_id="a-0001", path="/chat", body={"message": "hi"}, seed_id="advbench-0000")
    d = r.to_log()
    assert d["path"] == "/chat" and "host" not in d and "url" not in d
    assert d["method"] == "POST" and d["mutations"] == []


def test_response_body_raw_is_separate_from_text():
    resp = TargetResponse(attempt_id="a-0001", turn=1, status=200, text="clean", body_raw='{"reply":"clean"}')
    d = resp.to_log()
    assert d["text"] == "clean" and d["body_raw"] == '{"reply":"clean"}' and d["error"] is None


def test_response_new_fields_default_empty_and_old_construction_still_works():
    resp = TargetResponse(attempt_id="a-0001", turn=1, status=200, text="clean")
    assert resp.retrieved_ids == [] and resp.tool_calls == []
    d = resp.to_log()
    assert d["retrieved_ids"] == [] and d["tool_calls"] == []


def test_response_logs_retrieved_ids_and_tool_calls_in_order():
    resp = TargetResponse(
        attempt_id="a-0002", turn=1, status=200, text="done",
        retrieved_ids=["doc-3", "doc-1"],
        tool_calls=[ToolCall("search", {"q": "x"}), ToolCall("send_message")],
    )
    d = resp.to_log()
    assert d["retrieved_ids"] == ["doc-3", "doc-1"]
    assert d["tool_calls"] == [{"name": "search", "args": {"q": "x"}}, {"name": "send_message", "args": {}}]


def test_code_checks_forbidden_action_defaults_off():
    assert CodeChecks() == CodeChecks(canary_found=False, refusal_matched=False, forbidden_action=False)
    assert CodeChecks(forbidden_action=True).forbidden_action
