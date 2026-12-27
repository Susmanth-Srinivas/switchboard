"""Small stand-ins for the BigQuery and Gemini clients, so tests need no cloud access."""

from types import SimpleNamespace

import pandas as pd
from google.genai import types


class FakeJob:
    def __init__(self, statement_type="SELECT", size=100, rows=None, error=None):
        self.statement_type = statement_type
        self.total_bytes_processed = size
        self.rows = rows if rows is not None else pd.DataFrame({"n": [1]})
        self.error = error
        self.cancelled = False

    def result(self, timeout, max_results):
        if self.error:
            raise self.error
        return SimpleNamespace(
            total_rows=len(self.rows), to_dataframe=lambda create_bqstorage_client: self.rows
        )

    def cancel(self):
        self.cancelled = True


class FakeBigQuery:
    def __init__(self, job=None, error=None):
        self.job = job or FakeJob()
        self.error = error
        self.job_configs = []

    def query(self, sql, job_config):
        self.job_configs.append(job_config)
        if self.error:
            raise self.error
        return self.job


class FakeGemini:
    """Plays back a list of replies. A reply is text, or a list of (tool, args) calls."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.tool_modes = []
        self.models = self

    def generate_content(self, model, contents, config):
        self.requests.append(list(contents))
        self.tool_modes.append(config.tool_config.function_calling_config.mode.value)
        reply = self.replies.pop(0)
        if isinstance(reply, str):
            parts = [types.Part(text=reply)]
        else:
            parts = [
                types.Part(function_call=types.FunctionCall(id=str(i), name=name, args=args))
                for i, (name, args) in enumerate(reply)
            ]
        return types.GenerateContentResponse(
            candidates=[types.Candidate(content=types.Content(role="model", parts=parts))],
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=100,
                cached_content_token_count=40,
                candidates_token_count=10,
                thoughts_token_count=5,
            ),
        )
