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
    final_reply: str | None = None  # the last message, kept to explain a missing answer
    finish_reason: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    model_calls: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    verifier_retries: int = 0  # stays 0 until the verifier exists
