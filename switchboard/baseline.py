"""The baseline: one Gemini agent, one prompt, three tools, no verifier."""

import re

from google import genai
from google.genai import types

from switchboard import config
from switchboard.agent_run import AgentRun, ToolCall
from switchboard.warehouse import QueryError

MAX_MODEL_CALLS = 12
ROWS_SHOWN_TO_MODEL = 20

LAST_TURN_MESSAGE = (
    "This is your last turn and tools are off. Reply now with your best final query "
    "in one ```sql block, even if you are not sure."
)

SYSTEM_PROMPT = f"""You answer questions about data by writing BigQuery SQL.

How to work:
1. Use list_tables and get_schema to find the tables and columns you need.
2. Use run_sql to test your query, and fix it if it fails or looks wrong.
3. When you are sure, reply with the final query in one ```sql block.

Rules:
- Write one SELECT statement in GoogleSQL. WITH is fine.
- Put full table names in backticks, such as `project.dataset.table`.
- For date sharded tables, use a wildcard such as `project.dataset.events_*`
  and filter on _TABLE_SUFFIX.
- Queries that scan too much data are refused, so select only what you need.
- Return the columns the question asks for.
- You have {MAX_MODEL_CALLS} turns. Each tool result says how many are left. On the last turn
  you cannot use tools, so reply with your best final query, even if you are not sure.
"""


def tool(name, description, argument, argument_description):
    """All three tools take exactly one string argument."""
    return types.FunctionDeclaration(
        name=name,
        description=description,
        parameters_json_schema={
            "type": "object",
            "properties": {argument: {"type": "string", "description": argument_description}},
            "required": [argument],
        },
    )


TOOLS = types.Tool(
    function_declarations=[
        tool("list_tables", "List the tables in a dataset.", "dataset", "project.dataset"),
        tool(
            "get_schema",
            "Get the columns, size and sample rows of one table. "
            "For a sharded table, pass one real shard such as events_20210101.",
            "table",
            "project.dataset.table",
        ),
        tool("run_sql", "Run a SELECT query and see the first rows.", "sql", "GoogleSQL query"),
    ]
)


class BaselineAgent:
    name = "baseline"

    def __init__(self, warehouse, client=None, model=config.MODEL):
        self.warehouse = warehouse
        self.model = model
        self.client = client or genai.Client(
            enterprise=True,
            location=config.MODEL_LOCATION,
            http_options=types.HttpOptions(
                timeout=300_000,  # milliseconds
                retry_options=types.HttpRetryOptions(attempts=5),
            ),
        )

    def answer(self, question, datasets, notes=""):
        run = AgentRun()
        contents = [
            types.Content(
                role="user", parts=[types.Part(text=build_prompt(question, datasets, notes))]
            )
        ]

        for turns_left in range(MAX_MODEL_CALLS, 0, -1):
            mode = "AUTO"
            if turns_left == 1:
                # Turn tools off and say so, because the model has to give its answer now.
                mode = "NONE"
                contents.append(
                    types.Content(role="user", parts=[types.Part(text=LAST_TURN_MESSAGE)])
                )
            response = self.client.models.generate_content(
                model=self.model,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    tools=[TOOLS],
                    tool_config=types.ToolConfig(
                        function_calling_config=types.FunctionCallingConfig(mode=mode)
                    ),
                ),
            )
            run.model_calls += 1
            add_usage(run, response.usage_metadata)

            if not response.function_calls or turns_left == 1:
                run.final_reply = response.text
                if response.candidates:
                    run.finish_reason = str(response.candidates[0].finish_reason)
                run.sql = extract_sql(response.text)
                return run

            # Send the model's own message back unchanged. It carries the thought
            # signatures that Gemini needs to continue its reasoning.
            contents.append(response.candidates[0].content)
            results = [
                self.call_tool(call, run, turns_left - 1) for call in response.function_calls
            ]
            contents.append(types.Content(role="user", parts=results))

    def call_tool(self, call, run, turns_left):
        args = call.args or {}
        bytes_scanned = 0
        try:
            if call.name == "list_tables":
                output = self.warehouse.list_tables(args["dataset"])
            elif call.name == "get_schema":
                output = self.warehouse.get_schema(args["table"])
            elif call.name == "run_sql":
                result = self.warehouse.run_select(args["sql"])
                bytes_scanned = result.bytes_scanned
                output = {
                    "total_rows": result.total_rows,
                    "first_rows": result.rows.head(ROWS_SHOWN_TO_MODEL).to_csv(index=False),
                }
            else:
                raise QueryError(f"There is no tool named {call.name}.")
            error = None
            response = {"output": output}
        except KeyError as missing:
            error = f"Missing argument {missing}."
            response = {"error": error}
        except QueryError as query_error:
            error = str(query_error)
            response = {"error": error}

        response["turns_left"] = turns_left
        run.tool_calls.append(
            ToolCall(call.name, args, ok=error is None, error=error, bytes_scanned=bytes_scanned)
        )
        return types.Part(
            function_response=types.FunctionResponse(id=call.id, name=call.name, response=response)
        )


def build_prompt(question, datasets, notes):
    prompt = f"Question: {question}\n\nDatasets: {', '.join(datasets)}"
    if notes:
        prompt += f"\n\nBackground notes:\n{notes}"
    return prompt


def extract_sql(text):
    """Take the last code block, since the model may show earlier drafts first."""
    blocks = re.findall(
        r"```(?:googlesql|bigquery|sql)?\s*\n(.*?)```", text or "", re.DOTALL | re.IGNORECASE
    )
    return blocks[-1].strip() if blocks else None


def usage_cost(model, usage):
    """Cost in USD of one model call."""
    spent = AgentRun()
    add_usage(spent, usage)
    return config.model_cost(model, spent.input_tokens, spent.cached_tokens, spent.output_tokens)


def add_usage(run, usage):
    run.input_tokens += usage.prompt_token_count or 0
    run.cached_tokens += usage.cached_content_token_count or 0
    # Thinking tokens are billed as output tokens.
    run.output_tokens += (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
