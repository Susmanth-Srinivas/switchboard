import json
from pathlib import Path

import httpx
import pytest
import yaml
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool, ToolException

from evals.run import measure_bytes
from switchboard import config
from switchboard.baseline import LAST_TURN_MESSAGE, MAX_MODEL_CALLS, ROWS_SHOWN_TO_MODEL
from switchboard.sql_agent import COLUMNS_SHOWN_TO_VERIFIER, SqlAgent, column_text
from switchboard.warehouse import Warehouse
from tests.fakes import FakeBigQuery

FINAL = "Done.\n```sql\nSELECT 1 AS n\n```"
RUN_FINAL = [("run_sql", {"sql": "SELECT 1 AS n"})]


class FakeModel:
    """Plays back a list of replies. A reply is text, or a list of (tool, args) calls."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.tool_choices = []

    def bind_tools(self, tools, tool_choice="auto"):
        return FakeBoundModel(self, tool_choice)


class FakeBoundModel:
    def __init__(self, model, tool_choice):
        self.model = model
        self.tool_choice = tool_choice

    def invoke(self, messages):
        self.model.requests.append(messages)
        self.model.tool_choices.append(self.tool_choice)
        reply = self.model.replies.pop(0)
        text = reply if isinstance(reply, str) else ""
        calls = [] if isinstance(reply, str) else reply
        return AIMessage(
            text,
            tool_calls=[{"name": n, "args": a, "id": str(i)} for i, (n, a) in enumerate(calls)],
            usage_metadata={
                "input_tokens": 100,
                "output_tokens": 15,
                "total_tokens": 115,
                "input_token_details": {"cache_read": 40},
            },
        )


def make_tool(name, function):
    """Build a tool that answers in the same shape as the MCP adapter."""

    async def run(**args):
        return [{"type": "text", "text": text} for text in function(args)]

    schema = {"type": "object", "properties": {"sql": {"type": "string"}}}
    return StructuredTool(
        name=name,
        description=name,
        args_schema=schema,
        coroutine=run,
        handle_tool_error=lambda error: [{"type": "text", "text": str(error)}],
    )


def fake_run_sql(args):
    sql = args["sql"]
    if "bad" in sql:
        raise ToolException("Syntax error")
    if "denied" in sql:
        response = httpx.Response(500, request=httpx.Request("POST", "http://toolbox"))
        raise ExceptionGroup("mcp", [httpx.HTTPStatusError("500", request=None, response=response)])
    if "down" in sql:
        raise ExceptionGroup("mcp", [httpx.ConnectError("no server")])
    return ['{"n":1}']


# What Toolbox returns for a table, cut down to the keys we read.
TABLE_INFO = json.dumps(
    {
        "Name": "orders",
        "Schema": [
            {"Name": "id", "Type": "INTEGER", "Description": "One per order"},
            {
                "Name": "items",
                "Type": "RECORD",
                "Repeated": True,
                "Schema": [{"Name": "price", "Type": "FLOAT"}],
            },
        ],
    }
)
ORDERS = {"project": "p", "dataset": "d", "table": "orders"}
ORDERS_COLUMNS = "id INTEGER: One per order\nitems REPEATED RECORD\nitems.price FLOAT"


def make_agent(replies):
    shards = ['"users"', '"events_20210101"', '"events_20210102"', '"events_20210103"']
    tools = [
        make_tool("run_sql", fake_run_sql),
        make_tool("list_tables", lambda args: shards),
        make_tool("get_schema", lambda args: [TABLE_INFO]),
    ]
    return SqlAgent(tools=tools, llm=FakeModel(replies))


def ask(agent):
    return agent.answer("How many?", ["p.d"])


def test_agent_runs_a_tool_then_answers():
    agent = make_agent([RUN_FINAL, FINAL])
    run = ask(agent)
    assert run.sql == "SELECT 1 AS n"
    assert run.model_calls == 2
    assert (run.input_tokens, run.cached_tokens, run.output_tokens) == (200, 80, 30)
    # The final query already ran as a tool call, so it is not run a second time.
    assert len(run.tool_calls) == 1


def test_untested_final_sql_is_run_before_it_is_handed_in():
    run = ask(make_agent([FINAL]))
    assert run.sql == "SELECT 1 AS n"
    assert [call.name for call in run.tool_calls] == ["run_sql"]


def test_failing_final_sql_goes_back_to_the_model():
    agent = make_agent(["```sql\nSELECT bad\n```", FINAL])
    run = ask(agent)
    assert run.sql == "SELECT 1 AS n"
    assert [call.ok for call in run.tool_calls] == [False, True]
    assert "Syntax error" in agent.llm.model.requests[1][-1].text


def test_reply_without_sql_goes_back_to_the_model():
    assert ask(make_agent(["I am not sure.", FINAL])).sql == "SELECT 1 AS n"


def test_tool_errors_are_recorded_and_sent_back():
    calls = [("run_sql", {"sql": "SELECT bad"}), ("run_sql", {"sql": "denied"}), ("drop", {})]
    agent = make_agent([calls, FINAL])
    run = ask(agent)
    assert [call.ok for call in run.tool_calls] == [False, False, False, True]
    results = [message.text for message in agent.llm.model.requests[1][-3:]]
    assert "Syntax error" in results[0]
    assert "refused" in results[1]
    assert "no tool named drop" in results[2]


def test_toolbox_outage_is_not_treated_as_a_wrong_answer():
    with pytest.raises(ExceptionGroup):
        ask(make_agent([[("run_sql", {"sql": "down"})], FINAL]))


def test_date_shards_are_folded():
    agent = make_agent([[("list_tables", {})], FINAL])
    ask(agent)
    assert "events_* (3 tables" in agent.llm.model.requests[1][-1].text


def test_columns_of_the_tables_it_read_are_kept_for_the_verifier():
    agent = make_agent([[("get_schema", ORDERS)], FINAL])
    run = ask(agent)
    assert run.tables == {"p.d.orders": ORDERS_COLUMNS}
    # The agent's own model still reads everything that Toolbox sent.
    assert TABLE_INFO in agent.llm.model.requests[1][-1].text


def test_a_very_wide_table_is_cut_for_the_verifier():
    fields = [{"Name": f"c{i}", "Type": "STRING"} for i in range(COLUMNS_SHOWN_TO_VERIFIER + 5)]
    lines = column_text(json.dumps({"Schema": fields})).splitlines()
    assert len(lines) == COLUMNS_SHOWN_TO_VERIFIER + 1
    assert lines[-1] == "... and 5 more columns"


def test_table_info_in_an_unknown_shape_is_passed_on_as_it_is():
    assert column_text("not json") == "not json"


def test_last_turn_turns_tools_off():
    agent = make_agent([RUN_FINAL] * (MAX_MODEL_CALLS - 1) + ["```sql\nSELECT 2\n```"])
    run = ask(agent)
    assert run.sql == "SELECT 2"
    assert run.result == '{"n":1}'  # run once more, so the caller gets its rows
    assert run.model_calls == MAX_MODEL_CALLS
    assert agent.llm.model.tool_choices == ["auto"] * (MAX_MODEL_CALLS - 1) + ["none"]
    assert agent.llm.model.requests[-1][-1].text == LAST_TURN_MESSAGE


def test_failing_query_on_the_last_turn_is_handed_in():
    run = ask(make_agent([RUN_FINAL] * (MAX_MODEL_CALLS - 1) + ["```sql\nSELECT bad\n```"]))
    assert run.sql == "SELECT bad"
    assert run.result is None


def test_agent_gives_up_at_the_turn_limit():
    run = ask(make_agent([RUN_FINAL] * MAX_MODEL_CALLS))
    assert run.sql is None
    assert run.model_calls == MAX_MODEL_CALLS


def test_bytes_are_measured_for_queries_that_ran():
    calls = [("run_sql", {"sql": "SELECT bad"}), ("run_sql", {"sql": "SELECT 1", "dry_run": True})]
    run = ask(make_agent([calls, FINAL]))
    measure_bytes(run, Warehouse(FakeBigQuery()))
    assert [call.bytes_scanned for call in run.tool_calls] == [0, 0, 100]


def test_toolbox_config_has_the_same_limits_as_the_code():
    source = next(yaml.safe_load_all(Path("tools.yaml").read_text()))
    assert source["writeMode"] == "blocked"
    assert source["maximumBytesBilled"] == config.MAX_BYTES_BILLED
    assert source["maxQueryResultRows"] == ROWS_SHOWN_TO_MODEL
    assert source["location"] == config.BIGQUERY_LOCATION
