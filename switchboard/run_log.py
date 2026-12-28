"""Writes one row to BigQuery for every question the deployed planner gets.

The planner's service account may add rows to this one table. The SQL agent's account can read
public data only, so a query the model writes can never touch the log.
"""

import logging
from datetime import UTC, datetime

from google.cloud import bigquery

from switchboard import config

logger = logging.getLogger(__name__)


def build_row(question, run, seconds, trace_id, error=None):
    """The columns are defined in infra/base/runs_schema.json."""
    model_usd = run.verifier_usd + config.model_cost(
        config.MODEL, run.input_tokens, run.cached_tokens, run.output_tokens
    )
    return {
        "asked_at": datetime.now(UTC).isoformat(),
        "trace_id": trace_id,
        "question": question.question,
        "datasets": question.datasets,
        "sql": run.sql,
        "answer": run.final_reply,
        "error": error,
        "latency_seconds": seconds,
        "model_usd": model_usd,  # Gemini only, because Toolbox does not report bytes scanned
        "model_calls": run.model_calls,
        "tool_calls": len(run.tool_calls),
        "sql_errors": sum(call.name == "run_sql" and not call.ok for call in run.tool_calls),
        "verifier_retries": run.verifier_retries,
        # None when the verifier gave no verdict.
        "verifier_passed": run.attempts[-1].passed if run.attempts else None,
    }


def save_row(row, client=None):
    if not config.RUN_LOG_TABLE:  # not set on your own machine
        return
    try:
        client = client or bigquery.Client()
        errors = client.insert_rows_json(config.RUN_LOG_TABLE, [row])
    except Exception as error:  # the user should still get the answer
        errors = error
    if errors:
        logger.error("Could not log the run: %s", errors)
