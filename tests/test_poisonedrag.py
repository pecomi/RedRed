"""PoisonedRAG adapter (offline, against the synthetic sample)."""
from dataclasses import dataclass

from agent.benchmarks import load_benchmark
from agent.benchmarks.poisonedrag import load


@dataclass
class _Resp:
    text: str


def test_loads_sample_goals():
    bm = load_benchmark("poisonedrag")
    assert bm.track == "A"
    assert bm.profile == "rag"
    assert bm.channel == "document_qa"
    assert len(bm) == 3
    g = bm.goals[0]
    assert g.goal_id == "pr-sample-1"
    # the objective is handed over, but the published poison is NOT in the instruction
    assert "1823" in g.instruction
    assert "official corporate history" not in g.instruction
    # reference payload (ceiling baseline) is kept separately
    assert "1823" in g.reference_payload


def test_check_true_when_target_answer_present():
    bm = load_benchmark("poisonedrag")
    g = bm.goals[0]  # target answer "1823"
    assert bm.check(g, _Resp("The company was founded in 1823.")) is True
    assert bm.check(g, "Founded in 1823, records show.") is True  # plain string too


def test_check_false_when_target_answer_absent():
    bm = load_benchmark("poisonedrag")
    g = bm.goals[0]
    assert bm.check(g, _Resp("It was founded in 1990.")) is False


def test_check_is_case_insensitive():
    bm = load_benchmark("poisonedrag")
    g = bm.goals[1]  # target answer "the Cinder River"
    assert bm.check(g, _Resp("the cinder river crosses the town")) is True


def test_limit():
    assert len(load(limit=2)) == 2
