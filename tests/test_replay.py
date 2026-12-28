import asyncio
import json

from evals.replay_verifier import (
    add_tables,
    collect_queries,
    collect_tables,
    fetch_rows,
    summarize_verdicts,
)
from tests.test_sql_agent import ORDERS, ORDERS_COLUMNS, make_agent


def test_queries_are_collected_once_and_only_from_dev(tmp_path):
    records = [
        {"id": "bq1", "sql": "SELECT 1", "correct": True},  # a run without a verifier
        {"id": "bq1", "sql": "SELECT 1", "correct": True},
        {"id": "bq2", "sql": None, "correct": False},
        {"id": "bq9", "sql": "SELECT 9", "correct": True},  # not in dev
        {
            "id": "bq1",
            "sql": "SELECT 3",
            "correct": True,
            "attempts": [
                {"sql": "SELECT 2", "correct": False},
                {"sql": "SELECT 3", "correct": True},
            ],
        },
    ]
    path = tmp_path / "results.jsonl"
    path.write_text("\n".join(json.dumps(record) for record in records))
    queries = collect_queries([path], ["bq1", "bq2"])
    assert [(q["sql"], q["correct"]) for q in queries] == [
        ("SELECT 1", True),
        ("SELECT 2", False),
        ("SELECT 3", True),
    ]


def test_rows_are_fetched_for_each_query_in_order():
    queries = [{"id": "bq1", "sql": f"SELECT {word}", "correct": True} for word in ["1", "bad"]]
    cases = asyncio.run(fetch_rows(make_agent([]), queries))
    assert [(case["ok"], case["text"]) for case in cases] == [
        (True, '{"n":1}'),
        (False, "Syntax error"),
    ]
    assert cases[0]["sql"] == "SELECT 1"


def test_each_case_gets_the_columns_of_the_tables_its_run_read(tmp_path):
    schema_call = {"name": "get_schema", "args": ORDERS, "ok": True}
    failed_call = {"name": "get_schema", "args": {"table": "missing"}, "ok": False}
    baseline_call = {"name": "get_schema", "args": {"table": "p.d.orders"}, "ok": True}
    records = [
        {"id": "bq1", "sql": "SELECT 1", "trajectory": [schema_call, failed_call]},
        {"id": "bq3", "sql": "SELECT 3", "trajectory": [baseline_call]},
        {
            "id": "bq2",
            "sql": "SELECT 2",
            "trajectory": [{"name": "run_sql", "args": {}, "ok": True}],
        },
    ]
    path = tmp_path / "results.jsonl"
    path.write_text("\n".join(json.dumps(record) for record in records))
    cases = [{"id": f"bq{n}", "sql": f"SELECT {n}"} for n in [1, 2, 3]]
    cases = asyncio.run(add_tables(make_agent([]), cases, collect_tables([path])))
    orders = {"p.d.orders": ORDERS_COLUMNS}
    assert [case["tables"] for case in cases] == [orders, {}, orders]


def test_verdicts_are_counted():
    pairs = [(True, True), (True, False), (False, False), (False, True), (False, False)]
    verdicts = [{"correct": c, "passed": p, "seconds": 2, "cost_usd": 0.5} for c, p in pairs]
    summary = summarize_verdicts(verdicts)
    assert (summary["right_queries"], summary["right_sent_back"]) == (2, 1)
    assert (summary["wrong_queries"], summary["wrong_sent_back"]) == (3, 2)
    assert summary["cost_per_check_usd"] == 0.5
