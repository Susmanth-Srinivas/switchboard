"""The front door: a small web server around the planner.

  python -m switchboard.planner_server

It has one route:

    POST /ask   {"question": "...", "datasets": ["project.dataset"], "notes": "optional"}

The planner is the only agent that people call. It is plain JSON and not A2A, so curl is enough.
"""

import functools
import logging
import time

from pydantic import BaseModel, Field, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from switchboard import config
from switchboard.agent_run import AgentRun
from switchboard.planner import PlannerAgent
from switchboard.run_log import build_row, save_row
from switchboard.server import current_trace_id, serve

logger = logging.getLogger(__name__)


class Question(BaseModel):
    question: str = Field(min_length=1)
    datasets: list[str] = Field(min_length=1)
    notes: str = ""


@functools.cache
def get_planner():
    """Built on the first question, not at startup, because it needs the other two agents."""
    return PlannerAgent(verifier_url=config.VERIFIER_URL)


def answer(question):
    """Answer one question and log it, also when it fails."""
    start = time.perf_counter()
    run = AgentRun()
    error = None
    try:
        run = get_planner().answer(question.question, question.datasets, question.notes)
    except Exception as exception:  # an outage, such as an agent that does not respond
        logger.exception("The question was not answered")
        error = f"{type(exception).__name__}: {exception}"
    trace_id = current_trace_id()
    save_row(build_row(question, run, time.perf_counter() - start, trace_id, error))
    return run, trace_id, error


async def ask(request):
    try:
        question = Question.model_validate_json(await request.body())
    except ValidationError as error:
        problems = error.errors(include_url=False, include_context=False, include_input=False)
        return JSONResponse({"error": problems}, status_code=422)
    # The planner blocks until it is done, so it gets its own thread.
    run, trace_id, error = await run_in_threadpool(answer, question)
    if error:
        body = {"error": "An agent could not finish. Try again.", "trace_id": trace_id}
        return JSONResponse(body, status_code=502)
    return JSONResponse(
        {"answer": run.final_reply, "sql": run.sql, "rows": run.result, "trace_id": trace_id}
    )


app = Starlette(routes=[Route("/ask", ask, methods=["POST"])])


if __name__ == "__main__":
    serve(app, config.PLANNER_URL)
