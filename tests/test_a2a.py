"""The planner and the SQL agent talk over real HTTP here. Only the models and BigQuery are fake."""

import threading
import time

import httpx
import pytest
import uvicorn
from google.adk.models import BaseLlm, LlmResponse
from google.genai import types

from switchboard.baseline import MAX_MODEL_CALLS
from switchboard.planner import MAX_PLANNER_CALLS, PlannerAgent
from switchboard.sql_agent_server import build_app
from tests.test_sql_agent import FINAL, RUN_FINAL, make_agent

PORT = 8765
URL = f"http://127.0.0.1:{PORT}"
PLAN = "Count every row."


class FakePlannerModel(BaseLlm):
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
def serve():
    """Start the SQL agent's A2A server with the given model replies."""
    servers = []

    def start(replies):
        agent = make_agent(replies)
        app = build_app(agent, URL)
        server = uvicorn.Server(uvicorn.Config(app, port=PORT, log_level="error"))
        thread = threading.Thread(target=server.run)
        thread.start()
        servers.append((server, thread))
        while not server.started:
            time.sleep(0.01)
        return agent

    yield start
    for server, thread in servers:
        server.should_exit = True
        thread.join()


def ask(replies):
    llm = FakePlannerModel(replies=replies, requests=[])
    run = PlannerAgent(llm=llm, sql_agent_url=URL).answer("How many?", ["p.d"], "Some notes.")
    return run, llm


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
