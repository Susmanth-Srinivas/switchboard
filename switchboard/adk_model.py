"""The Gemini client that both ADK agents use."""

from google.adk.models import Gemini
from google.genai import types

from switchboard import config


def build_gemini(model=config.MODEL):
    return Gemini(
        model=model,
        client_kwargs={
            "enterprise": True,
            "location": config.MODEL_LOCATION,
            "http_options": types.HttpOptions(timeout=300_000),  # milliseconds
        },
        retry_options=types.HttpRetryOptions(attempts=5),
    )
