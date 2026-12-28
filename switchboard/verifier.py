"""The verifier: an ADK agent that checks a query and its rows against the question.

  python -m switchboard.verifier

It runs as its own A2A server, like the SQL agent. It makes one model call per check and has no
tools. It sees the columns of the tables that the SQL agent read, but not the data. It never
fixes the SQL itself, it only says what is wrong. The planner decides what to do with the
verdict.
"""

from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from google.adk.a2a.utils.agent_to_a2a import to_a2a
from google.adk.agents import LlmAgent
from google.genai import types
from pydantic import BaseModel, Field

from switchboard import config
from switchboard.adk_model import build_gemini
from switchboard.agent_run import describe_run
from switchboard.server import serve

INSTRUCTION = """You review a BigQuery query that another agent wrote to answer a question. You get
the question, its background notes, the columns of the tables that the agent looked at, the query,
and at most the first 20 rows it returned.

Compare the query with the question, one point at a time:
1. Columns. Does each column in the query mean what the question asks about? Read the names and
   descriptions in the table list, and look for a similar column that fits the question better.
2. Filters. Is every condition in the question there, with the right values and dates? Does the
   query add a condition that nobody asked for?
3. Measure. Does it count or add up the right thing? Look for rows counted where the question
   means different people or items, and for one kind of event used in place of another.
4. Grouping and order. Is it one row per thing the question asks about, with the right ranking
   and the right number of rows?
5. Output. Are all the requested values there, in the form the question and the notes describe?
6. Rows. Do they make sense? No rows at all, only empty values, or impossible numbers usually
   mean that a filter or a join is wrong.

Rules:
- The question and the notes decide what is right, not your own opinion.
- You see the names, types and descriptions of the columns, not the data in them. Say that
  another column is better only if its name or description clearly fits the question better
  than the one in the query. If both could fit, pass it.
- A table that is not in the list was not looked at. Do not guess what is in it.
- Fail the query only for a mistake that you can point to and that changes the answer. Style,
  speed, column names and extra columns are not mistakes.
- If the question can be read in more than one way and the query follows one of them, pass it.
- A query that failed to run does not pass.
- Do not write SQL. Say what is wrong and what the question asks for instead.
"""


class Verdict(BaseModel):
    # The model fills these in from top to bottom, so it has to think before it decides.
    reasoning: str = Field(description="The six points, compared briefly one by one.")
    passed: bool = Field(description="True if the query answers the question.")
    feedback: str = Field(description="What to fix, in one or two sentences. Empty if it passed.")


def drop_part_metadata(callback_context, llm_request):
    """ADK calls this before the model.

    ADK marks the text that arrives over A2A with metadata, and Gemini on Google Cloud refuses
    any request that has it. ADK only removes it by itself when an environment variable says that
    Google Cloud is in use, and we say that in code instead.
    """
    for content in llm_request.contents:
        for part in content.parts:
            part.part_metadata = None


def build_verifier(llm=None, thinking=config.VERIFIER_THINKING):
    return LlmAgent(
        name="verifier",
        model=llm or build_gemini(config.VERIFIER_MODEL),
        instruction=INSTRUCTION,
        output_schema=Verdict,  # Gemini has to reply with JSON in this shape
        generate_content_config=types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level=thinking)
        ),
        before_model_callback=drop_part_metadata,
    )


def build_card(url):
    # Without this, ADK writes the card itself and puts the whole instruction on it.
    return AgentCard(
        name="verifier",
        description="Checks whether a SQL query and its result answer a question.",
        version="0.1.0",
        supported_interfaces=[
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        capabilities=AgentCapabilities(streaming=False),
        default_input_modes=["text/plain"],
        default_output_modes=["application/json"],
        skills=[
            AgentSkill(
                id="check_sql_answer",
                name="Check a SQL answer",
                description=(
                    "Needs the question, the query and its first rows. Returns whether the "
                    "query passed, and what to fix if it did not."
                ),
                tags=["review", "sql"],
            )
        ],
    )


def build_request(prompt, run, tables):
    """The message to the verifier: the question, the tables the SQL agent read, its answer."""
    seen = "\n\n".join(f"{name}\n{columns}" for name, columns in tables.items())
    return f"{prompt}\n\nTables the agent looked at:\n{seen or 'None.'}\n\n{describe_run(run)}"


def build_app(url=config.VERIFIER_URL, llm=None):
    return to_a2a(build_verifier(llm), agent_card=build_card(url))


def main():
    serve(build_app(), config.VERIFIER_URL)


if __name__ == "__main__":
    main()
