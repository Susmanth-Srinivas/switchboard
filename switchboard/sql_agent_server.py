"""Puts the LangGraph SQL agent behind an A2A server, so other agents can call it over HTTP.

  python -m switchboard.sql_agent_server

The server has two routes:

    GET  /.well-known/agent-card.json   who the agent is and what it can do
    POST /                              send it a question

A caller only needs the A2A protocol. It does not see LangGraph, the prompt or the tools.
"""

import logging
from dataclasses import asdict
from urllib.parse import urlparse

import uvicorn
from a2a.helpers import new_data_part, new_task_from_user_message, new_text_message, new_text_part
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from a2a.utils.errors import UnsupportedOperationError
from starlette.applications import Starlette

from switchboard import config
from switchboard.sql_agent import SqlAgent

logger = logging.getLogger(__name__)


def build_card(url):
    return AgentCard(
        name="sql_agent",
        description="Answers a question about data in BigQuery by writing and running SQL.",
        version="0.1.0",
        supported_interfaces=[
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        # No streaming: the caller waits and gets the finished task in one response.
        capabilities=AgentCapabilities(streaming=False),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain", "application/json"],
        skills=[
            AgentSkill(
                id="answer_with_sql",
                name="Answer with SQL",
                description=(
                    "Finds the right tables, writes one SELECT query, tests it, and returns "
                    "the query with its first rows. Needs the question and the dataset names. "
                    "Read only."
                ),
                tags=["bigquery", "sql"],
                examples=[
                    "Question: Which corpus has the most distinct words?\n\n"
                    "Datasets: bigquery-public-data.samples"
                ],
            )
        ],
    )


class SqlAgentExecutor(AgentExecutor):
    """The bridge between the two: takes an A2A message, runs the graph, returns an artifact."""

    def __init__(self, agent):
        self.agent = agent

    async def execute(self, context, event_queue):
        # A2A wants the task itself first, then updates to it.
        task = context.current_task or new_task_from_user_message(context.message)
        await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        await updater.start_work()
        try:
            run = await self.agent.run(context.get_user_input())
        except Exception as error:  # an outage, such as Toolbox or Gemini being down
            logger.exception("The SQL agent could not finish")
            await updater.failed(new_text_message(f"SQL agent failed: {type(error).__name__}"))
            return
        # The text is for the planner's model. The data is for code: SQL, tool calls and tokens.
        parts = [new_text_part(describe(run)), new_data_part(asdict(run))]
        await updater.add_artifact(parts, name="answer")
        await updater.complete()

    async def cancel(self, context, event_queue):
        raise UnsupportedOperationError()


def describe(run):
    if run.sql is None:
        return "I could not write a query for this question."
    rows = run.result or "The query failed, and there were no turns left to fix it."
    return f"Query:\n{run.sql}\n\nFirst rows:\n{rows}"


def build_app(agent, url=config.SQL_AGENT_URL):
    card = build_card(url)
    handler = DefaultRequestHandler(
        agent_executor=SqlAgentExecutor(agent), task_store=InMemoryTaskStore(), agent_card=card
    )
    return Starlette(
        routes=create_agent_card_routes(card) + create_jsonrpc_routes(handler, rpc_url="/")
    )


def main():
    url = urlparse(config.SQL_AGENT_URL)
    uvicorn.run(build_app(SqlAgent()), host=url.hostname, port=url.port)


if __name__ == "__main__":
    main()
