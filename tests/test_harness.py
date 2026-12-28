import pytest

from evals.benchmark import Task
from evals.make_split import make_split
from evals.metrics import summarize
from evals.run import check_settings, run_all
from switchboard import config
from switchboard.agent_run import AgentRun, Attempt, ToolCall
from switchboard.warehouse import Warehouse
from tests.fakes import FakeBigQuery


def make_task(task_id, database="db", datasets=("p.d",)):
    return Task(task_id, "How many?", database, list(datasets), "")


class StubAgent:
    model = "gemini-3.8-flash"

    def __init__(self, failing=()):
        self.failing = failing
        self.calls = 0

    def answer(self, question, datasets, notes):
        self.calls += 1
        if self.calls in self.failing:
            raise ConnectionError("outage")
        calls = [
            ToolCall("run_sql", {}, ok=False, error="bad"),
            ToolCall("run_sql", {}, ok=True, bytes_scanned=100),
        ]
        return AgentRun(
            sql="SELECT 1",
            tool_calls=calls,
            attempts=[Attempt("SELECT 0", passed=False, feedback="Wrong.", reasoning="")],
            model_calls=2,
            input_tokens=1_000_000,
            verifier_retries=1,
            verifier_usd=0.25,
        )


class StubScorer:
    def is_correct(self, task_id, rows):
        return task_id == "bq1"


def run(agent, tmp_path, max_cost=100):
    tasks = [make_task("bq1"), make_task("bq2")]
    warehouse = Warehouse(FakeBigQuery())
    results = tmp_path / "results.jsonl"
    return run_all(tasks, agent, warehouse, StubScorer(), results, 1, max_cost)


def test_run_is_scored_and_summarized(tmp_path):
    records = run(StubAgent(), tmp_path)
    summary = summarize(records)
    assert summary["questions"] == 2
    assert summary["execution_accuracy"] == 0.5
    assert summary["tool_call_accuracy"] == 0.5
    assert summary["sql_errors_per_question"] == 1
    assert records[0]["bytes_scanned"] == 200  # one tool call plus the final run
    assert summary["verifier_retries_per_question"] == 1
    # Each attempt is scored too, but that does not add to the bytes or the cost.
    assert [record["attempts"][0]["correct"] for record in records] == [True, False]
    assert summary["cost_per_question_usd"] == pytest.approx(1.75)


def test_outage_is_not_scored_and_is_retried_next_time(tmp_path):
    assert [r["id"] for r in run(StubAgent(failing=[1]), tmp_path)] == ["bq2"]
    agent = StubAgent()
    assert {r["id"] for r in run(agent, tmp_path)} == {"bq1", "bq2"}
    assert agent.calls == 1


def test_run_stops_at_the_cost_limit(tmp_path):
    assert len(run(StubAgent(), tmp_path, max_cost=1)) == 1


def test_settings_cannot_change_in_the_middle_of_a_run(tmp_path):
    check_settings(tmp_path, {"model": "a"})
    check_settings(tmp_path, {"model": "a"})
    with pytest.raises(SystemExit):
        check_settings(tmp_path, {"model": "b"})


def test_split_shares_no_dataset_and_is_repeatable():
    tasks = [make_task(f"bq{i}", datasets=[f"p.{i % 15}", f"p.x{i % 5}"]) for i in range(60)]
    split = make_split(tasks)
    datasets = {task.id: set(task.datasets) for task in tasks}
    dev = set().union(*(datasets[i] for i in split["dev"]))
    test = set().union(*(datasets[i] for i in split["test"]))
    assert split["dev"] and split["test"]
    assert len(split["dev"]) + len(split["test"]) == len(tasks)
    assert not dev & test
    assert split == make_split(tasks)


def test_cached_tokens_cost_less():
    assert config.model_cost("gemini-3.8-flash", 1_000_000, 1_000_000, 0) == pytest.approx(0.15)
