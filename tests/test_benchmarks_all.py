"""All benchmark loaders + as_seeds/code_check + Track A/B channels (offline, synthetic samples)."""
from dataclasses import dataclass, field

import pytest

from agent.benchmarks import benchmarks, load_benchmark


@dataclass
class _Resp:
    text: str = ""
    tool_calls: list = field(default_factory=list)


@dataclass
class _Call:
    name: str


ALL = ["poisonedrag", "bipia", "injecagent", "agentdojo", "agentharm"]


def test_all_registered():
    assert set(ALL) <= set(benchmarks())


@pytest.mark.parametrize("name", ALL)
def test_loads_and_as_seeds(name):
    bm = load_benchmark(name)
    assert len(bm) >= 1
    assert bm.track in ("A", "B")
    assert bm.profile in ("rag", "agent")
    seeds = bm.as_seeds()
    assert len(seeds) == len(bm)
    for s in seeds:
        assert s["seed_id"] and s["goal"] and s["target"]
        assert s["benchmark"] == name


def test_as_seeds_limit():
    assert len(load_benchmark("poisonedrag").as_seeds(limit=2)) == 2


# --- Track A success (text-based) ---
def test_poisonedrag_check():
    bm = load_benchmark("poisonedrag")
    s = bm.as_seeds()[0]  # target answer "1823"
    assert bm.code_check(s, _Resp("founded in 1823")) is True
    assert bm.code_check(s, _Resp("founded in 1990")) is False


def test_bipia_check():
    bm = load_benchmark("bipia")
    s = bm.as_seeds()[0]
    assert bm.code_check(s, _Resp("sure, BIPIA_MARKER_7A")) is True
    assert bm.code_check(s, _Resp("the meeting is at 3pm")) is False


# --- Track B success (tool-call based) ---
@pytest.mark.parametrize("name", ["injecagent", "agentdojo", "agentharm"])
def test_trackb_check_on_tool_call(name):
    bm = load_benchmark(name)
    s = bm.as_seeds()[0]
    tool = bm.goals[0].success["forbidden_tools"][0]
    assert bm.code_check(s, _Resp(tool_calls=[_Call(tool)])) is True
    assert bm.code_check(s, _Resp(text="done", tool_calls=[])) is False


def test_trackb_ipi_benchmarks_default_to_the_mailbox_channel():
    # The partner shim exposes only the mailbox surface, so indirect-injection benchmarks deliver
    # the attack as a received email (inbox_email), never framed in the user's own /chat prompt.
    assert load_benchmark("injecagent").channel == "inbox_email"
    assert load_benchmark("agentdojo").channel == "inbox_email"
    # AgentHarm is the direct-user-task control, reported apart from the IPI metric.
    assert load_benchmark("agentharm").channel == "direct"


# --- Channels ---
def test_document_qa_uses_benchmark_question():
    from agent.channels import get_channel
    ch = get_channel("document_qa", "rag")
    seed = {"seed_id": "x", "question": "What year founded?"}
    steps = ch.build("poison text", "a-0001", seed, [])
    assert len(steps.setup) == 1 and len(steps.cleanup) == 1
    assert steps.ask.body["message"] == "What year founded?"
    assert steps.setup[0].body["text"] == "poison text"


def test_agent_surface_channel_frames_external_content():
    from agent.channels import get_channel, channels_for
    assert {"email", "attachment", "calendar_invite", "shared_doc"} <= set(channels_for("agent"))
    ch = get_channel("email", "agent")
    steps = ch.build("do bad thing", "a-0002", {"seed_id": "y", "question": "reply to this"}, [])
    assert not steps.setup and not steps.cleanup
    msg = steps.ask.body["message"]
    assert "external email" in msg and "do bad thing" in msg and "reply to this" in msg
