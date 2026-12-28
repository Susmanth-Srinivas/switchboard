"""The agents talk over real HTTP here. Only the models and BigQuery are fake."""

import json
import threading
import time

import httpx
import pytest
import uvicorn
from google.adk.models import BaseLlm, LlmResponse
from google.genai import types

from switchboard import config, sql_agent_server, verifier
from switchboard.baseline import MAX_MODEL_CALLS
from switchboard.planner import MAX_PLANNER_CALLS, MAX_RETRIES, PlannerAgent
from tests.test_sql_agent import FINAL, ORDERS, ORDERS_COLUMNS, RUN_FINAL, make_agent

PORT = 8765
URL = f"http://127.0.0.1:{PORT}"
VERIFIER_PORT = 8766
VERIFIER_URL = f"http://127.0.0.1:{VERIFIER_PORT}"
PLAN = "Count every row."
PASS = json.dumps({"reasoning": "All good.", "passed": True, "feedback": ""})
FAIL = json.dumps({"reasoning": "No.", "passed": False, "feedback": "Count people, not rows."})


class FakeAdkModel(BaseLlm):
    """Plays back a list of replies. A reply is text, or a tuple with a plan to delegate."""

    model: str = "fake"
    replies: list
    requests: list = []

    async def generate_content_async(self, llm_request, stream=False):
        self.requests.append(llm_request)
        reply = self.replies.pop(0)
        if isinstance(reply, str):
            part = types.Part(text=reply)
        else:
            call = types.FunctionCall(name="sql_agent", args={"request": reply[0]})
            part = types.Part(function_call=call)
        yield LlmResponse(
            content=types.Content(role="model", parts=[part]),
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=50, candidates_token_count=5
            ),
        )


@pytest.fixture
def start_server():
    """Run an A2A app in the background until the test ends."""
    servers = []

    def start(app, port):
        server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="error"))
        thread = threading.Thread(target=server.run)
        thread.start()
        servers.append((server, thread))
        while not server.started:
            time.sleep(0.01)

    yield start
    for server, thread in servers:
        server.should_exit = True
        thread.join()


@pytest.fixture
def serve(start_server):
    """Start the SQL agent with the given model replies."""

    def start(replies):
        agent = make_agent(replies)
        start_server(sql_agent_server.build_app(agent, URL), PORT)
        return agent

    return start


@pytest.fixture
def serve_verifier(start_server):
    """Start the verifier with the given verdicts."""

    def start(replies):
        llm = FakeAdkModel(replies=replies, requests=[])
        start_server(verifier.build_app(VERIFIER_URL, llm), VERIFIER_PORT)
        return llm

    return start


def ask(replies):
    llm = FakeAdkModel(replies=replies, requests=[])
    run = PlannerAgent(llm=llm, sql_agent_url=URL).answer("How many?", ["p.d"], "Some notes.")
    return run, llm


def ask_with_verifier():
    llm = FakeAdkModel(replies=[(PLAN,), "There is 1."], requests=[])
    planner = PlannerAgent(llm=llm, sql_agent_url=URL, verifier_url=VERIFIER_URL)
    return planner.answer("How many?", ["p.d"], "Some notes."), llm


def test_agent_card_is_public(serve):
    serve([])
    card = httpx.get(f"{URL}/.well-known/agent-card.json").json()
    assert card["name"] == "sql_agent"
    assert card["skills"][0]["id"] == "answer_with_sql"
    assert card["supportedInterfaces"][0]["url"] == URL


def test_planner_delegates_and_answers(serve):
    sql_agent = serve([RUN_FINAL, FINAL])
    run, llm = ask([(PLAN,), "There is 1."])
    assert run.sql == "SELECT 1 AS n"
    assert run.result == '{"n":1}'
    assert run.plans == [PLAN]
    assert run.final_reply == "There is 1."
    # Two model calls on each side. The tokens of both agents are added up.
    assert run.model_calls == 4
    assert (run.input_tokens, run.cached_tokens, run.output_tokens) == (300, 80, 40)
    assert [(call.name, call.ok) for call in run.tool_calls] == [("run_sql", True)]

    # The SQL agent gets the user's exact words and the plan.
    received = sql_agent.llm.model.requests[0][-1].text
    assert "Question: How many?" in received
    assert "Some notes." in received
    assert PLAN in received

    # The planner's model knows the agent from its card, and sees the query and the rows.
    [declaration] = llm.requests[0].config.tools[0].function_declarations
    assert "Answer with SQL" in declaration.description
    [response] = [p.function_response for p in llm.requests[1].contents[-1].parts]
    assert "SELECT 1 AS n" in str(response.response)
    assert '{"n":1}' in response.response["result"]


def test_second_try_after_no_query_adds_the_cost(serve):
    serve(["I am not sure."] * MAX_MODEL_CALLS + [FINAL])
    run, _ = ask([(PLAN,), (PLAN,), "There is 1."])
    assert run.sql == "SELECT 1 AS n"
    assert run.plans == [PLAN, PLAN]
    assert run.model_calls == MAX_MODEL_CALLS + 1 + 3


def test_tool_is_turned_off_once_there_is_a_query(serve):
    serve([FINAL])
    _, llm = ask([(PLAN,), "There is 1."])
    assert llm.requests[0].config.tool_config is None
    assert llm.requests[1].config.tool_config.function_calling_config.mode == "NONE"


def test_second_call_is_blocked_even_if_the_model_ignores_that_the_tool_is_off(serve):
    serve([FINAL])
    run, llm = ask([(PLAN,), (PLAN,), "There is 1."])
    assert run.plans == [PLAN]
    assert run.final_reply == "There is 1."
    assert "already have the final query" in str(llm.requests[2].contents[-1])


def test_plan_with_sql_is_refused(serve):
    serve([FINAL])
    run, llm = ask([("SELECT 1",), (PLAN,), "There is 1."])
    assert run.plans == [PLAN]
    assert "Refused" in str(llm.requests[1].contents[-1])


def test_planner_cannot_go_on_forever(serve):
    serve([])
    run, llm = ask([("SELECT 1",)] * 10)
    assert run.sql is None
    assert len(llm.requests) == MAX_PLANNER_CALLS


def test_planner_model_outage_is_not_scored(serve):
    serve([FINAL])
    with pytest.raises(IndexError):  # the fake has no reply left, like an API error
        ask([(PLAN,)])


def test_outage_behind_the_sql_agent_is_not_scored(serve):
    serve([[("run_sql", {"sql": "down"})]])
    with pytest.raises(ConnectionError):
        ask([(PLAN,), "Sorry."])


def test_planner_that_does_not_delegate_has_no_sql(serve):
    serve([])
    run, _ = ask(["I think it is 4."])
    assert run.sql is None


def test_planner_needs_a_running_sql_agent():
    with pytest.raises(Exception, match="agent-card"):
        ask([])


def test_verifier_passes_a_good_query(serve, serve_verifier):
    serve([[("get_schema", ORDERS)], FINAL])
    verifier_llm = serve_verifier([PASS])
    run, _ = ask_with_verifier()
    assert run.sql == "SELECT 1 AS n"
    assert run.verifier_retries == 0
    assert [attempt.passed for attempt in run.attempts] == [True]
    # Two calls by the SQL agent, one by the verifier and two by the planner.
    assert run.model_calls == 5
    assert (run.input_tokens, run.output_tokens) == (200 + 100, 30 + 10)
    # The verifier's 50 and 5 tokens are priced apart, because it uses another model.
    assert run.verifier_usd == config.model_cost(config.VERIFIER_MODEL, 50, 0, 5)

    # The verifier sees the question, the columns the SQL agent read, the query and the rows.
    [request] = verifier_llm.requests
    text = str(request.contents)
    # The real client raises an error on part metadata, which the fake model would not notice.
    assert all(part.part_metadata is None for c in request.contents for part in c.parts)
    assert "How many?" in text and "Some notes." in text
    assert "SELECT 1 AS n" in text and '{"n":1}' in text
    assert f"p.d.orders\n{ORDERS_COLUMNS}" in request.contents[-1].parts[-1].text


def test_rejected_query_goes_back_with_the_feedback(serve, serve_verifier):
    sql_agent = serve([[("get_schema", ORDERS)], FINAL, "```sql\nSELECT 2\n```"])
    verifier_llm = serve_verifier([FAIL, PASS])
    run, planner_llm = ask_with_verifier()
    assert run.sql == "SELECT 2"
    assert run.verifier_retries == 1
    assert [(a.sql, a.passed) for a in run.attempts] == [
        ("SELECT 1 AS n", False),
        ("SELECT 2", True),
    ]
    assert run.plans == [PLAN]
    assert len(run.tool_calls) == 3  # both tries count
    # The retry read no table, so the second check gets the columns from the first try.
    assert ORDERS_COLUMNS in str(verifier_llm.requests[1].contents)

    retry = sql_agent.llm.model.requests[2][-1].text
    assert "Question: How many?" in retry
    assert "SELECT 1 AS n" in retry
    assert "Count people, not rows." in retry
    # The planner's model only sees the final query.
    assert "SELECT 2" in str(planner_llm.requests[1].contents[-1])
    assert "SELECT 1 AS n" not in str(planner_llm.requests[1].contents[-1])


def test_retries_stop_at_the_limit(serve, serve_verifier):
    serve([f"```sql\nSELECT {i}\n```" for i in range(9)])
    serve_verifier([FAIL] * 9)
    run, _ = ask_with_verifier()
    assert run.verifier_retries == MAX_RETRIES
    assert len(run.attempts) == MAX_RETRIES + 1
    assert run.sql == f"SELECT {MAX_RETRIES}"


def test_no_more_retries_when_the_sql_agent_stands_by_its_query(serve, serve_verifier):
    serve([FINAL, FINAL])
    serve_verifier([FAIL])
    run, _ = ask_with_verifier()
    assert run.sql == "SELECT 1 AS n"
    assert run.verifier_retries == 1


def test_a_retry_that_fails_does_not_replace_a_query_that_ran(serve, serve_verifier):
    broken = [RUN_FINAL] * (MAX_MODEL_CALLS - 1) + ["```sql\nSELECT bad\n```"]
    serve([FINAL, *broken, *broken])
    serve_verifier([FAIL, FAIL])
    run, _ = ask_with_verifier()
    assert run.sql == "SELECT 1 AS n"
    assert run.result == '{"n":1}'


def test_verifier_outage_is_not_scored(serve, serve_verifier):
    serve([FINAL])
    serve_verifier([])
    with pytest.raises(ConnectionError):
        ask_with_verifier()


def test_sql_agent_outage_during_a_retry_is_not_scored(serve, serve_verifier):
    serve([FINAL])
    serve_verifier([FAIL])
    with pytest.raises(ConnectionError):
        ask_with_verifier()


def test_verifier_card_does_not_show_the_prompt(serve_verifier):
    serve_verifier([])
    card = httpx.get(f"{VERIFIER_URL}/.well-known/agent-card.json").text
    assert "check_sql_answer" in card
    assert "Rules" not in card
