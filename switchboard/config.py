"""Settings shared by the agents and the eval harness."""

import os

MODEL = os.environ.get("SWITCHBOARD_MODEL", "gemini-3.5-flash-lite")
# The verifier is the one agent on a stronger model. On 225 saved dev queries, Flash-Lite caught
# 8 of the 62 wrong ones, and this model caught 26. evals/replay_verifier.py repeats that test.
VERIFIER_MODEL = os.environ.get("SWITCHBOARD_VERIFIER_MODEL", "gemini-3.8-flash")
# How hard the verifier thinks: low, medium or high. Flash-Lite also has minimal.
VERIFIER_THINKING = "low"
MODEL_LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "global")

# The public datasets live in the US multi region, so queries must run there.
BIGQUERY_LOCATION = "US"

GIB = 1024**3
TIB = 1024**4

# One query may never bill more than this. tools.yaml has the same number.
MAX_BYTES_BILLED = 20 * GIB
QUERY_TIMEOUT_SECONDS = 120
MAX_RESULT_ROWS = 10_000

# Where the MCP Toolbox server listens. sql_agent is the toolset in tools.yaml.
TOOLBOX_URL = os.environ.get("TOOLBOX_URL", "http://127.0.0.1:5050/mcp/sql_agent")

# Where the SQL agent's A2A server listens. The planner reads its agent card from here.
SQL_AGENT_URL = os.environ.get("SQL_AGENT_URL", "http://127.0.0.1:8001")

# Where the verifier's A2A server listens.
VERIFIER_URL = os.environ.get("VERIFIER_URL", "http://127.0.0.1:8002")

# Where the planner's web server listens. This is the only one that people call.
PLANNER_URL = os.environ.get("PLANNER_URL", "http://127.0.0.1:8000")

# The table that the deployed planner logs to, such as my-project.switchboard_logs.runs.
RUN_LOG_TABLE = os.environ.get("RUN_LOG_TABLE")

# USD list prices. Gemini prices are per million tokens on the global endpoint.
# The 3.8 Flash price is the standard one that starts on 2027-01-01, not the 2026
# intro price, so that runs from before and after that date can be compared.
# Source: https://cloud.google.com/gemini-enterprise-agent-platform/generative-ai/pricing
MODEL_PRICES = {
    "gemini-3.8-flash": {"input": 1.50, "cached": 0.15, "output": 7.50},
    "gemini-3.5-flash-lite": {"input": 0.30, "cached": 0.03, "output": 2.50},
}
# Source: https://cloud.google.com/bigquery/pricing
BIGQUERY_PRICE_PER_TIB = 6.25


def model_cost(model, input_tokens, cached_tokens, output_tokens):
    """Cost in USD. Cached tokens are part of the input tokens, at a lower price."""
    price = MODEL_PRICES[model]
    fresh_tokens = input_tokens - cached_tokens
    return (
        fresh_tokens * price["input"]
        + cached_tokens * price["cached"]
        + output_tokens * price["output"]
    ) / 1_000_000


def query_cost(bytes_scanned):
    return bytes_scanned / TIB * BIGQUERY_PRICE_PER_TIB
