import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from switchboard import config, planner_server, run_log
from switchboard.agent_run import AgentRun, Attempt, ToolCall

SCHEMA = json.loads(Path("infra/base/runs_schema.json").read_text())
QUESTION = {"question": "How many?", "datasets": ["p.d"]}
RUN = AgentRun(
    sql="SELECT 1 AS n",
    result='{"n":1}',
    final_reply="There is 1.",
    tool_calls=[ToolCall("run_sql", {}, ok=False), ToolCall("run_sql", {}, ok=True)],
    model_calls=4,
    input_tokens=1_000_000,
    attempts=[Attempt("SELECT 1 AS n", passed=True, feedback="", reasoning="Good.")],
    verifier_usd=0.5,
)


class FakeTable:
    def __init__(self, errors=()):
        self.rows = []
        self.errors = errors

    def insert_rows_json(self, table, rows):
        self.rows += rows
        return self.errors


@pytest.fixture
def ask(monkeypatch):
    """Send a question to a planner that gives a fixed answer. Returns the response and the log."""

    def send(body, answer):
        table = FakeTable()
        monkeypatch.setattr(config, "RUN_LOG_TABLE", "p.logs.runs")
        monkeypatch.setattr(run_log.bigquery, "Client", lambda: table)
        monkeypatch.setattr(planner_server, "get_planner", lambda: SimpleNamespace(answer=answer))
        return TestClient(planner_server.app).post("/ask", json=body), table.rows

    return send


def test_answers_and_logs_the_question(ask):
    response, [row] = ask(QUESTION, lambda *args: RUN)
    assert response.json() == {
        "answer": "There is 1.",
        "sql": "SELECT 1 AS n",
        "rows": '{"n":1}',
        "trace_id": None,
    }
    assert row["question"] == "How many?"
    assert row["model_usd"] == 0.5 + config.MODEL_PRICES[config.MODEL]["input"]
    assert (row["tool_calls"], row["sql_errors"], row["verifier_passed"]) == (2, 1, True)


def test_outage_is_logged_but_not_shown(ask):
    def fail(*args):
        raise ConnectionError("secret address")

    response, [row] = ask(QUESTION, fail)
    assert response.status_code == 502
    assert "secret address" not in response.text
    assert row["error"] == "ConnectionError: secret address"


def test_bad_request_never_reaches_the_planner(ask):
    response, rows = ask({"question": "How many?"}, None)
    assert response.status_code == 422
    assert rows == []


def test_row_matches_the_table(ask):
    """Terraform makes the table from this file, and BigQuery refuses rows that do not fit."""
    _, [row] = ask(QUESTION, lambda *args: RUN)
    assert list(row) == [column["name"] for column in SCHEMA]
    for column in SCHEMA:
        if column["mode"] == "REQUIRED":
            assert row[column["name"]] is not None


def test_answer_survives_a_broken_log(monkeypatch):
    monkeypatch.setattr(config, "RUN_LOG_TABLE", "p.logs.runs")
    run_log.save_row({}, FakeTable(errors=["no such column"]))
