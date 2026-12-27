from switchboard.baseline import LAST_TURN_MESSAGE, MAX_MODEL_CALLS, BaselineAgent, extract_sql
from switchboard.warehouse import Warehouse
from tests.fakes import FakeBigQuery, FakeGemini

FINAL = "Done.\n```sql\nSELECT 1 AS n\n```"


def make_agent(replies):
    return BaselineAgent(Warehouse(FakeBigQuery()), client=FakeGemini(replies))


def test_agent_runs_a_tool_then_answers():
    agent = make_agent([[("run_sql", {"sql": "SELECT 1 AS n"})], FINAL])
    run = agent.answer("How many?", ["p.d"])
    assert run.sql == "SELECT 1 AS n"
    assert run.model_calls == 2
    assert run.tool_calls[0].ok
    assert run.tool_calls[0].bytes_scanned == 100
    assert (run.input_tokens, run.cached_tokens, run.output_tokens) == (200, 80, 30)
    # The second request holds the question, the model's call and the tool result.
    assert [content.role for content in agent.client.requests[1]] == ["user", "model", "user"]


def test_bad_tool_calls_are_recorded_and_sent_back():
    agent = make_agent([[("drop_table", {}), ("run_sql", {})], FINAL])
    run = agent.answer("How many?", ["p.d"])
    assert [call.ok for call in run.tool_calls] == [False, False]
    reply = agent.client.requests[1][-1].parts
    assert "no tool named" in reply[0].function_response.response["error"]
    assert "Missing argument" in reply[1].function_response.response["error"]


def test_last_turn_turns_tools_off_so_the_agent_must_answer():
    tool_calls = [[("run_sql", {"sql": "SELECT 1"})]] * (MAX_MODEL_CALLS - 1)
    agent = make_agent([*tool_calls, FINAL])
    run = agent.answer("How many?", ["p.d"])
    assert run.sql == "SELECT 1 AS n"
    assert agent.client.tool_modes == ["AUTO"] * (MAX_MODEL_CALLS - 1) + ["NONE"]
    tool_result, last_message = agent.client.requests[-1][-2:]
    assert tool_result.parts[0].function_response.response["turns_left"] == 1
    assert last_message.parts[0].text == LAST_TURN_MESSAGE


def test_agent_stops_at_the_turn_limit():
    agent = make_agent([[("run_sql", {"sql": "SELECT 1"})]] * (MAX_MODEL_CALLS + 5))
    run = agent.answer("How many?", ["p.d"])
    assert run.sql is None
    assert run.model_calls == MAX_MODEL_CALLS


def test_extract_sql_takes_the_last_block():
    assert extract_sql("```sql\nSELECT 1\n```\nBetter:\n```sql\nSELECT 2\n```") == "SELECT 2"
    assert extract_sql("```\nSELECT 3\n```") == "SELECT 3"
    assert extract_sql("I do not know.") is None
    assert extract_sql(None) is None
