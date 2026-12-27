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
class AgentRun:
    sql: str | None = None  # the final answer, or None if the agent gave up
    result: str | None = None  # the first rows that sql returned, as text
    final_reply: str | None = None  # the last message, kept to explain a missing answer
    finish_reason: str | None = None
    plans: list[str] = field(default_factory=list)  # what the planner asked for, if there is one
    replies_without_sql: list[str] = field(default_factory=list)  # why the planner had to ask again
    tool_calls: list[ToolCall] = field(default_factory=list)
    model_calls: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    verifier_retries: int = 0  # stays 0 until the verifier exists


def agent_run_from_dict(data):
    """Rebuild an AgentRun that travelled over A2A, where every number becomes a float."""
    data = {k: int(v) if isinstance(v, float) else v for k, v in data.items()}
    calls = [
        ToolCall(**{**call, "bytes_scanned": int(call["bytes_scanned"])})
        for call in data["tool_calls"]
    ]
    return AgentRun(**{**data, "tool_calls": calls})
