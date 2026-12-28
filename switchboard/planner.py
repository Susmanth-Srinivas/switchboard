"""The planner: an ADK agent that plans, then hands the work to the SQL agent over A2A.

  python -m switchboard.planner "Which corpus has the most words?" bigquery-public-data.samples

What happens for one question:

    1. The planner has read the SQL agent's card, so its model knows what that agent can do.
    2. The model writes a short plan and calls the SQL agent with it.
    3. ADK sends the question and the plan to the SQL agent as an A2A message.
    4. The SQL agent returns its query and rows.
    5. Code sends them to the verifier, also over A2A. If the verifier finds a mistake, the SQL
       agent gets the query back with the feedback, up to MAX_RETRIES times.
    6. The model answers in plain English.

The planner has no database access. It only knows the other agents by their URLs.
"""

import argparse
import asyncio

from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.helpers import get_data_parts, new_text_part
from a2a.types import TaskState
from google.adk.a2a.agent import A2aRemoteAgentConfig
from google.adk.a2a.agent.config import RequestInterceptor
from google.adk.agents import LlmAgent, RunConfig
from google.adk.agents.invocation_context import LlmCallsLimitExceededError
from google.adk.agents.remote_a2a_agent import RemoteA2aAgent
from google.adk.runners import InMemoryRunner
from google.adk.tools.agent_tool import AgentTool
from google.genai import types

from switchboard import config
from switchboard.adk_model import build_gemini
from switchboard.agent_run import AgentRun, Attempt, agent_run_from_dict, describe_run
from switchboard.baseline import add_usage, build_prompt, usage_cost
from switchboard.identity import http_client
from switchboard.verifier import Verdict, build_request

# One call to plan and one to answer, with room for one refused plan and one more try.
MAX_PLANNER_CALLS = 4

# How often the verifier can send a query back.
MAX_RETRIES = 2

# Goes between the question and the plan in the A2A message.
PLAN_HEADER = """
A planner suggests these steps. It has not seen the tables, so change them if the data says so.
Your final reply is still the query in one ```sql block.
"""

# Goes between the question and the rejected query. The SQL agent keeps nothing between tasks, so
# it gets everything it needs again.
RETRY_HEADER = """
This question was answered before, and a reviewer sent the query back. The reviewer has not seen
the tables and can be wrong. Check the problem against the data first. If the reviewer is right,
fix the query. If not, return the same query again.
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

    def __init__(self, llm=None, sql_agent_url=config.SQL_AGENT_URL, verifier_url=None):
        """Without a verifier_url, every query is accepted. The evals compare both ways."""
        self.model = config.MODEL
        self.llm = llm or build_gemini()
        self.card = asyncio.run(read_card(sql_agent_url))
        self.verifier_card = None
        if verifier_url:
            self.name = "verifier"
            self.verifier_card = asyncio.run(read_card(verifier_url))

    def answer(self, question, datasets, notes=""):
        """Same signature and same return type as the baseline, so evals/run.py can score it."""
        return asyncio.run(self.run(build_prompt(question, datasets, notes)))

    async def run(self, prompt):
        """All calls to the other agents share one HTTP client, which adds the identity token."""
        async with http_client() as client:
            return await self.run_with(ClientFactory(ClientConfig(httpx_client=client)), prompt)

    async def run_with(self, a2a_clients, prompt):
        plans = []  # what the planner asked for, filled in by add_question
        remote_runs = []  # what the SQL agent sent back, filled in by save_result
        attempts = []  # what the verifier said about each query, filled in by verify
        verifier_usage = []  # its tokens, one entry for each check

        def check_request(tool, args, tool_context):
            """ADK calls this before the tool. Returning text skips the call."""
            if best_run(remote_runs).sql:
                return "You already have the final query. Answer the user now."
            if "SELECT" in args.get("request", ""):
                return "Refused. The request has SQL in it. Send the steps in plain English."

        def answer_when_done(callback_context, llm_request):
            """ADK calls this before the model. Once there is a query, turn the tool off.

            The model sometimes calls it anyway, which is why check_request looks too.
            """
            if best_run(remote_runs).sql:
                llm_request.config.tool_config = types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(mode="NONE")
                )

        async def add_question(context, message, parameters):
            """Send the user's exact words too, so no detail of the question gets lost."""
            text = message.parts[0].text
            header = RETRY_HEADER
            if not attempts:  # nothing was rejected yet, so this is a plan
                header = PLAN_HEADER
                plans.append(text)
            del message.parts[:]
            message.parts.extend([new_text_part(prompt), new_text_part(header + text)])
            return message, parameters

        async def save_result(context, response, event):
            """Keep the SQL, tool calls and tokens, which the planner's model does not see."""
            task, _ = response
            if task.status.state == TaskState.TASK_STATE_COMPLETED:
                [data] = get_data_parts(task.artifacts[0].parts)
                remote_runs.append(agent_run_from_dict(data))
            return event

        async def verify(run):
            """Ask the verifier about one query."""
            verifier = RemoteA2aAgent(
                name="verifier", agent_card=self.verifier_card, a2a_client_factory=a2a_clients
            )
            request = build_request(prompt, run, tables_seen(remote_runs))
            events = await run_agent(verifier, request)
            verdict, usage = read_verdict(events)
            verifier_usage.append(usage)
            attempts.append(Attempt(sql=run.sql, **verdict.model_dump()))
            return verdict

        async def check_answer(tool, args, tool_context, tool_response):
            """ADK calls this after the tool. This is the retry loop.

            What it returns replaces the tool's answer, so the planner's model only sees the
            final query.
            """
            if self.verifier_card is None or attempts or not best_run(remote_runs).sql:
                return None  # no verifier, already checked, or nothing to check
            for retries in range(MAX_RETRIES + 1):
                run = remote_runs[-1]
                verdict = await verify(run)
                if verdict.passed or retries == MAX_RETRIES:
                    break
                runs_before = len(remote_runs)
                await run_agent(sql_agent, f"{describe_run(run)}\n\nProblem: {verdict.feedback}")
                if len(remote_runs) == runs_before:
                    raise ConnectionError("The SQL agent did not finish a retry.")
                if remote_runs[-1].sql in (None, run.sql):
                    break  # it gave up or stands by its query, so asking again will not help
            return {"result": describe_run(best_run(remote_runs))}

        hooks = RequestInterceptor(before_request=add_question, after_request=save_result)
        sql_agent = RemoteA2aAgent(
            name=self.card.name,
            description=describe_card(self.card),
            agent_card=self.card,
            a2a_client_factory=a2a_clients,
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
            after_tool_callback=check_answer,
            before_model_callback=answer_when_done,
        )
        events = await run_agent(planner, prompt)
        return to_agent_run(events, plans, remote_runs, attempts, verifier_usage)


async def read_card(url):
    async with http_client() as client:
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


def read_verdict(events):
    """Get the verdict and the tokens it cost out of the verifier's reply."""
    if not events or events[-1].error_message or not events[-1].content:
        raise ConnectionError("The verifier did not finish. Its own terminal says why.")
    verdict = Verdict.model_validate_json(events[-1].content.parts[-1].text)
    # The verifier's ADK server puts the token counts in the metadata of the A2A task.
    task = events[-1].custom_metadata["a2a:response"]
    usage = task["metadata"]["adk_usage_metadata"]
    return verdict, types.GenerateContentResponseUsageMetadata.model_validate(usage)


def best_run(remote_runs):
    """The newest query that ran. If none did, the newest one of any kind."""
    for run in reversed(remote_runs):
        if run.result:
            return run
    return remote_runs[-1] if remote_runs else AgentRun()


def tables_seen(remote_runs):
    """Every table the SQL agent read for this question. A retry often reads none again."""
    tables = {}
    for run in remote_runs:
        tables.update(run.tables)
    return tables


def to_agent_run(events, plans, remote_runs, attempts, verifier_usage):
    """Add up the work of all agents."""
    if len(plans) > len(remote_runs):
        # ADK gives a failed A2A call to the model as text. Raise, so it is not scored as wrong.
        raise ConnectionError("The SQL agent did not finish. Its own terminal says why.")

    # One query is the answer, but every try counts toward the cost.
    best = best_run(remote_runs)
    run = AgentRun(sql=best.sql, result=best.result, plans=plans, attempts=attempts)
    # The SQL agent runs once for each plan. Any run beyond that was a retry.
    run.verifier_retries = len(remote_runs) - len(plans)
    for remote in remote_runs:
        run.tool_calls += remote.tool_calls
        run.model_calls += remote.model_calls
        run.input_tokens += remote.input_tokens
        run.cached_tokens += remote.cached_tokens
        run.output_tokens += remote.output_tokens
    for usage in verifier_usage:
        run.model_calls += 1
        run.verifier_usd += usage_cost(config.VERIFIER_MODEL, usage)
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
    planner = PlannerAgent(verifier_url=config.VERIFIER_URL)
    run = planner.answer(args.question, args.datasets)
    for plan in run.plans:
        print(f"Plan:\n{plan}\n")
    for attempt in run.attempts:
        print(f"Verifier: {'passed' if attempt.passed else 'sent back. ' + attempt.feedback}\n")
    print(f"SQL:\n{run.sql}\n\nAnswer:\n{run.final_reply}")


if __name__ == "__main__":
    main()
