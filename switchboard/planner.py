"""The planner: an ADK agent that plans, then hands the work to the SQL agent over A2A.

  python -m switchboard.planner "Which corpus has the most words?" bigquery-public-data.samples

What happens for one question:

    1. The planner has read the SQL agent's card, so its model knows what that agent can do.
    2. The model writes a short plan and calls the SQL agent with it.
    3. ADK sends the question and the plan to the SQL agent as an A2A message.
    4. The SQL agent returns its query and rows, and the model answers in plain English.

The planner has no database access. It only knows the SQL agent by its URL.
"""

import argparse
import asyncio

import httpx
from a2a.client import A2ACardResolver
from a2a.helpers import get_data_parts, new_text_part
from a2a.types import TaskState
from google.adk.a2a.agent import A2aRemoteAgentConfig
from google.adk.a2a.agent.config import RequestInterceptor
from google.adk.agents import LlmAgent, RunConfig
from google.adk.agents.invocation_context import LlmCallsLimitExceededError
from google.adk.agents.remote_a2a_agent import RemoteA2aAgent
from google.adk.models import Gemini
from google.adk.runners import InMemoryRunner
from google.adk.tools.agent_tool import AgentTool
from google.genai import types

from switchboard import config
from switchboard.agent_run import AgentRun, agent_run_from_dict
from switchboard.baseline import add_usage, build_prompt

# One call to plan and one to answer, with room for one refused plan and one more try.
MAX_PLANNER_CALLS = 4

# Goes between the question and the plan. Without the reminder, a plan that ends with "return the
# month and the sales" reads like an order to reply with those values instead of a query.
PLAN_HEADER = """
A planner suggests these steps. It has not seen the tables, so change them if the data says so.
Your final reply is still the query in one ```sql block.
"""

INSTRUCTION = """You plan how to answer a question about data. Other agents do the work.

How to work:
1. Read the question and the background notes. Work out what is being asked: what to count or
   measure, which filters apply, how to group, and which columns the answer needs.
2. Call the agent that can do this. Your request is the plan, as two to five short steps in plain
   English. The agent already gets the full question, the datasets and the notes.
3. Reply to the user with the answer in one or two plain sentences, using the rows you got back.

Rules:
- Never write SQL. You cannot see the tables, so your SQL would be a guess, and the agent would
  copy it instead of looking at the data. A request with SQL in it is refused.
- Do not make up table names, column names or stored values.
- Do not guess about anything the question leaves open. Say that it is open.
- Ask for one query that answers the whole question.
- Call the agent once. Call it a second time only if it returned no query.

A good request looks like this:
1. Keep only orders that were delivered in 2019.
2. For each store, count the different customers, not the orders.
3. Return the store name and the count for the top five stores.
"""


class PlannerAgent:
    name = "planner"

    def __init__(self, llm=None, model=config.MODEL, sql_agent_url=config.SQL_AGENT_URL):
        self.model = model
        self.llm = llm or Gemini(
            model=model,
            client_kwargs={
                "enterprise": True,
                "location": config.MODEL_LOCATION,
                "http_options": types.HttpOptions(timeout=300_000),  # milliseconds
            },
            retry_options=types.HttpRetryOptions(attempts=5),
        )
        self.card = asyncio.run(read_card(sql_agent_url))

    def answer(self, question, datasets, notes=""):
        """Same signature and same return type as the baseline, so evals/run.py can score it."""
        return asyncio.run(self.run(build_prompt(question, datasets, notes)))

    async def run(self, prompt):
        plans = []  # what went to the SQL agent, filled in by add_question
        remote_runs = []  # what it sent back, filled in by save_result

        def check_request(tool, args, tool_context):
            """ADK calls this before the tool. Returning text skips the call."""
            if "SELECT" in args.get("request", ""):
                return "Refused. The request has SQL in it. Send the steps in plain English."

        def answer_when_done(callback_context, llm_request):
            """ADK calls this before the model. Once there is a query, turn the tool off."""
            if remote_runs and remote_runs[-1].sql:
                llm_request.config.tool_config = types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(mode="NONE")
                )

        async def add_question(context, message, parameters):
            """Send the user's exact words too, so the plan cannot lose or change a detail."""
            plan = message.parts[0].text
            plans.append(plan)
            del message.parts[:]
            message.parts.extend([new_text_part(prompt), new_text_part(PLAN_HEADER + plan)])
            return message, parameters

        async def save_result(context, response, event):
            """Keep the SQL, tool calls and tokens, which the planner's model does not see."""
            task, _ = response
            if task.status.state == TaskState.TASK_STATE_COMPLETED:
                [data] = get_data_parts(task.artifacts[0].parts)
                remote_runs.append(agent_run_from_dict(data))
            return event

        hooks = RequestInterceptor(before_request=add_question, after_request=save_result)
        sql_agent = RemoteA2aAgent(
            name=self.card.name,
            description=describe_card(self.card),
            agent_card=self.card,
            config=A2aRemoteAgentConfig(request_interceptors=[hooks]),
        )
        # AgentTool makes the remote agent a tool, so control comes back to the planner.
        # With sub_agents, the remote agent would take over the conversation instead.
        planner = LlmAgent(
            name="planner",
            model=self.llm,
            instruction=INSTRUCTION,
            tools=[AgentTool(sql_agent)],
            before_tool_callback=check_request,
            before_model_callback=answer_when_done,
        )
        events = await run_agent(planner, prompt)
        return to_agent_run(events, plans, remote_runs)


async def read_card(url):
    async with httpx.AsyncClient() as client:
        return await A2ACardResolver(client, url).get_agent_card()


def describe_card(card):
    """Turn the agent card into the tool description that the planner's model reads."""
    skills = [f"- {skill.name}: {skill.description}" for skill in card.skills]
    return "\n".join([card.description, "Skills:", *skills])


async def run_agent(agent, prompt):
    """Run an ADK agent on one message, in a fresh session. Returns every event."""
    events = []
    runner = InMemoryRunner(agent=agent, app_name="switchboard")
    session = await runner.session_service.create_session(app_name="switchboard", user_id="user")
    message = types.Content(role="user", parts=[types.Part(text=prompt)])
    try:
        async for event in runner.run_async(
            user_id="user",
            session_id=session.id,
            new_message=message,
            run_config=RunConfig(max_llm_calls=MAX_PLANNER_CALLS),
        ):
            events.append(event)
    except LlmCallsLimitExceededError:
        pass  # keep the SQL it already has, but stop it from spending more
    finally:
        await runner.close()
    return events


def to_agent_run(events, plans, remote_runs):
    """Add the planner's own work to what the SQL agent reported."""
    if len(plans) > len(remote_runs):
        # ADK gives a failed A2A call to the model as text. Raise, so it is not scored as wrong.
        raise ConnectionError("The SQL agent did not finish. Its own terminal says why.")

    # With two calls, the last query is the answer, and both count toward the cost.
    run = AgentRun(plans=plans)
    for remote in remote_runs:
        run.sql = remote.sql
        run.result = remote.result
        if remote.sql is None:
            run.replies_without_sql.append(f"{remote.finish_reason}: {remote.final_reply}")
        run.tool_calls += remote.tool_calls
        run.model_calls += remote.model_calls
        run.input_tokens += remote.input_tokens
        run.cached_tokens += remote.cached_tokens
        run.output_tokens += remote.output_tokens
    for event in events:
        if event.usage_metadata:
            run.model_calls += 1
            add_usage(run, event.usage_metadata)
        if event.is_final_response() and event.content:
            run.final_reply = "".join(part.text or "" for part in event.content.parts)
            run.finish_reason = str(event.finish_reason)
    return run


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("question")
    parser.add_argument("datasets", nargs="+", help="such as bigquery-public-data.samples")
    args = parser.parse_args()
    run = PlannerAgent().answer(args.question, args.datasets)
    for plan in run.plans:
        print(f"Plan:\n{plan}\n")
    print(f"SQL:\n{run.sql}\n\nAnswer:\n{run.final_reply}")


if __name__ == "__main__":
    main()
