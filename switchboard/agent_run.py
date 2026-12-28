"""What every agent returns, so the harness can score any of them the same way."""

from dataclasses import dataclass, field


@dataclass
class ToolCall:
    name: str
    args: dict
    ok: bool
    error: str | None = None
    bytes_scanned: int = 0


@dataclass
class Attempt:
    """One query that the verifier checked, and what it said."""

    sql: str
    passed: bool
    feedback: str
    reasoning: str


@dataclass
class AgentRun:
    sql: str | None = None  # the final answer, or None if the agent gave up
    result: str | None = None  # the first rows that sql returned, as text
    final_reply: str | None = None  # the last message, kept to explain a missing answer
    finish_reason: str | None = None
    plans: list[str] = field(default_factory=list)  # what the planner asked for, if there is one
    tool_calls: list[ToolCall] = field(default_factory=list)
    tables: dict[str, str] = field(default_factory=dict)  # each table it read, and its columns
    model_calls: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    attempts: list[Attempt] = field(default_factory=list)  # empty without a verifier
    verifier_usd: float = 0.0  # the verifier uses another model, so its cost is kept apart
    verifier_retries: int = 0  # times a rejected query went back to the SQL agent


def describe_run(run):
    """The answer as text, for a model to read."""
    if run.sql is None:
        return "I could not write a query for this question."
    rows = run.result or f"The query failed: {run.tool_calls[-1].error}"
    return f"Query:\n{run.sql}\n\nFirst rows:\n{rows}"


def agent_run_from_dict(data):
    """Rebuild an AgentRun that travelled over A2A, where every number becomes a float."""
    data = {k: int(v) if isinstance(v, float) else v for k, v in data.items()}
    data["verifier_usd"] = float(data["verifier_usd"])
    calls = [
        ToolCall(**{**call, "bytes_scanned": int(call["bytes_scanned"])})
        for call in data["tool_calls"]
    ]
    return AgentRun(**{**data, "tool_calls": calls})
