"""The SQL agent: a LangGraph graph whose BigQuery tools come from an MCP server.

The graph has three nodes:

    call_model --> run_tools --> call_model     the model asked for tools
    call_model --> check_sql --> END            the final SQL runs
                   check_sql --> call_model     it fails, so the model fixes it

The agent has no BigQuery client. It can only do what the Toolbox server allows,
and those rules are in tools.yaml.
"""

import asyncio
import json
import operator
from typing import Annotated, TypedDict

import httpx
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_mcp_adapters.client import MultiServerMCPClient
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from opentelemetry import trace

from switchboard import config
from switchboard.agent_run import AgentRun, ToolCall
from switchboard.baseline import (
    LAST_TURN_MESSAGE,
    MAX_MODEL_CALLS,
    ROWS_SHOWN_TO_MODEL,
    build_prompt,
    extract_sql,
)
from switchboard.warehouse import fold_shards

# The verifier gets the columns of every table the agent read. This keeps a very wide table from
# filling its prompt.
COLUMNS_SHOWN_TO_VERIFIER = 200

SYSTEM_PROMPT = f"""You answer questions about data by writing BigQuery SQL.

How to work:
1. Use list_tables and get_schema to find the tables and columns you need.
2. Use run_sql to look at sample values and to test your query. Fix it if it fails or looks wrong.
3. When you are sure, reply with the final query in one ```sql block.

Rules:
- Write one SELECT statement in GoogleSQL. WITH is fine.
- Put full table names in backticks, such as `project.dataset.table`.
- For date sharded tables, use a wildcard such as `project.dataset.events_*`
  and filter on _TABLE_SUFFIX.
- The tools take the project, the dataset and the table as separate arguments.
- Queries that scan too much data are refused, so select only what you need.
- run_sql shows at most {ROWS_SHOWN_TO_MODEL} rows. The real result may be longer.
- Return the columns the question asks for.
- You have {MAX_MODEL_CALLS} turns. Each tool result says how many are left. On the last turn
  you cannot use tools, so reply with your best final query, even if you are not sure.
"""

# Names the graph's steps in Cloud Trace. Without server.py's tracing setup this does nothing.
tracer = trace.get_tracer(__name__)


class State(TypedDict):
    # Annotated tells LangGraph how to merge what a node returns. Both lists grow.
    messages: Annotated[list, add_messages]
    tool_calls: Annotated[list[ToolCall], operator.add]
    results: Annotated[dict[str, str], operator.or_]  # each query that ran, and its rows
    tables: Annotated[dict[str, str], operator.or_]  # each table it read, and its columns
    sql: str | None  # the final answer


def load_mcp_tools():
    """Ask the Toolbox server which tools it has. Each one becomes a LangChain tool."""
    client = MultiServerMCPClient(
        {
            "toolbox": {
                "transport": "streamable_http",
                "url": config.TOOLBOX_URL,
                "timeout": config.QUERY_TIMEOUT_SECONDS,
                "sse_read_timeout": config.QUERY_TIMEOUT_SECONDS,
            }
        }
    )
    return asyncio.run(client.get_tools())


class SqlAgent:
    name = "langgraph"

    def __init__(self, tools=None, llm=None, model=config.MODEL):
        self.model = model
        tools = tools or load_mcp_tools()
        self.tools = {tool.name: tool for tool in tools}
        llm = llm or ChatGoogleGenerativeAI(
            model=model,
            vertexai=True,
            location=config.MODEL_LOCATION,
            timeout=300,  # seconds
            max_retries=5,
        )
        self.llm = llm.bind_tools(tools)
        self.llm_without_tools = llm.bind_tools(tools, tool_choice="none")
        self.graph = self.build_graph()

    def build_graph(self):
        graph = StateGraph(State)
        graph.add_node("call_model", self.call_model)
        graph.add_node("run_tools", self.run_tools)
        graph.add_node("check_sql", self.check_sql)
        graph.add_edge(START, "call_model")
        graph.add_conditional_edges("call_model", after_model, ["run_tools", "check_sql"])
        graph.add_edge("run_tools", "call_model")
        graph.add_conditional_edges("check_sql", after_check, ["call_model", END])
        return graph.compile()

    @tracer.start_as_current_span("call_model")
    def call_model(self, state):
        messages = [SystemMessage(SYSTEM_PROMPT), *state["messages"]]
        if turns_left(state) == 1:
            # Turn tools off and say so, because the model has to give its answer now.
            last_turn = HumanMessage(LAST_TURN_MESSAGE)
            reply = self.llm_without_tools.invoke([*messages, last_turn])
            return {"messages": [last_turn, reply]}
        return {"messages": [self.llm.invoke(messages)]}

    async def run_tools(self, state):
        messages = []
        records = []
        results = {}
        tables = {}
        for call in state["messages"][-1].tool_calls:
            ok, text = await self.call_tool(call["name"], call["args"])
            records.append(ToolCall(call["name"], call["args"], ok, error=None if ok else text))
            if ok and call["name"] == "run_sql" and not call["args"].get("dry_run"):
                results[call["args"]["sql"].strip()] = text
            if ok and call["name"] == "get_schema":
                tables[table_name(call["args"])] = column_text(text)
            messages.append(
                ToolMessage(
                    f"{text}\n\nTurns left: {turns_left(state)}",
                    tool_call_id=call["id"],
                    name=call["name"],
                    status="success" if ok else "error",
                )
            )
        return {"messages": messages, "tool_calls": records, "results": results, "tables": tables}

    async def check_sql(self, state):
        """Never hand in SQL that has not run. Send any error back to the model."""
        sql = extract_sql(state["messages"][-1].text)
        if sql in state["results"]:
            return {"sql": sql}

        records = []
        if sql is None:
            problem = "Your reply has no ```sql block."
        else:
            ok, text = await self.call_tool("run_sql", {"sql": sql})
            records.append(ToolCall("run_sql", {"sql": sql}, ok, error=None if ok else text))
            if ok:
                return {"sql": sql, "tool_calls": records, "results": {sql: text}}
            problem = f"Your final query failed: {text}"
        if turns_left(state) == 0:  # the model cannot fix it anymore, so hand it in as it is
            return {"sql": sql, "tool_calls": records}
        feedback = f"{problem}\nFix it and reply again. Turns left: {turns_left(state)}"
        return {"messages": [HumanMessage(feedback)], "tool_calls": records}

    async def call_tool(self, name, args):
        """Run one tool on the MCP server. Returns whether it worked, and the text."""
        if name not in self.tools:
            return False, f"There is no tool named {name}."
        request = {"type": "tool_call", "id": name, "name": name, "args": args}
        refused = None
        try:
            with tracer.start_as_current_span(f"tool {name}"):
                result = await self.tools[name].ainvoke(request)
        # The MCP client wraps its errors in an ExceptionGroup, which needs except*.
        # Toolbox answers 500 when BigQuery denies access, which is what happens when the
        # model makes up a table. If Toolbox is down, the error is not caught here, so the
        # question is not scored.
        except* httpx.HTTPStatusError:
            refused = "BigQuery refused this. Check that the project, dataset and table exist."
        except* httpx.TimeoutException:
            refused = f"This took longer than {config.QUERY_TIMEOUT_SECONDS} seconds."
        if refused:
            return False, refused

        ok = result.status == "success"
        lines = [block["text"] for block in result.content]
        if ok and name == "list_tables":
            lines = fold_shards([json.loads(line) for line in lines])
        return ok, "\n".join(lines) or "Nothing found."

    def answer(self, question, datasets, notes=""):
        """Same signature and same return type as the baseline, so evals/run.py can score it."""
        return asyncio.run(self.run(build_prompt(question, datasets, notes)))

    async def run(self, prompt):
        """The async version, for the A2A server, which already has an event loop."""
        start = {
            "messages": [HumanMessage(prompt)],
            "tool_calls": [],
            "results": {},
            "tables": {},
            "sql": None,
        }
        # The limit counts steps through the graph. Ours stops itself after MAX_MODEL_CALLS.
        end = await self.graph.ainvoke(start, {"recursion_limit": 3 * MAX_MODEL_CALLS})
        return to_agent_run(end)


def table_name(args):
    return ".".join(args.get(key, "") for key in ["project", "dataset", "table"])


def column_text(table_info):
    """Shorten what get_schema returned to one line per column, for the verifier.

    The model of this agent still reads the full text. Toolbox sends JSON with a Schema list.
    """
    try:
        lines = column_lines(json.loads(table_info)["Schema"])
    except (ValueError, KeyError, TypeError):
        return table_info[:5000]  # not the shape we know, so pass on the start as it is
    hidden = len(lines) - COLUMNS_SHOWN_TO_VERIFIER
    if hidden > 0:
        lines = [*lines[:COLUMNS_SHOWN_TO_VERIFIER], f"... and {hidden} more columns"]
    return "\n".join(lines)


def column_lines(fields, prefix=""):
    """Turn nested fields into lines such as 'geo.country STRING: description'."""
    lines = []
    for field in fields:
        name = prefix + field["Name"]
        repeated = "REPEATED " if field.get("Repeated") else ""
        description = f": {field['Description'][:200]}" if field.get("Description") else ""
        lines.append(f"{name} {repeated}{field['Type']}{description}")
        lines.extend(column_lines(field.get("Schema") or [], prefix=name + "."))
    return lines


def after_model(state):
    if state["messages"][-1].tool_calls and turns_left(state) > 0:
        return "run_tools"
    return "check_sql"


def after_check(state):
    if state["sql"] or turns_left(state) == 0:
        return END
    return "call_model"


def turns_left(state):
    return MAX_MODEL_CALLS - len(model_replies(state))


def model_replies(state):
    return [message for message in state["messages"] if isinstance(message, AIMessage)]


def to_agent_run(state):
    replies = model_replies(state)
    run = AgentRun(
        sql=state["sql"],
        result=state["results"].get(state["sql"]),
        final_reply=replies[-1].text,
        finish_reason=replies[-1].response_metadata.get("finish_reason"),
        tool_calls=state["tool_calls"],
        tables=state["tables"],
        model_calls=len(replies),
    )
    for reply in replies:
        usage = reply.usage_metadata
        run.input_tokens += usage["input_tokens"]
        run.cached_tokens += usage.get("input_token_details", {}).get("cache_read", 0)
        run.output_tokens += usage["output_tokens"]  # already includes thinking tokens
    return run
