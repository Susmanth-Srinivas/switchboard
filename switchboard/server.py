"""Starts an agent's web server, on your own machine or on Cloud Run.

On Cloud Run it also turns on tracing. One question then shows up in Cloud Trace as one tree with
the work of all three agents, because every request carries the id of the trace it belongs to.
"""

import os
from urllib.parse import urlparse

import google.auth
import uvicorn
from google.auth.transport.requests import AuthorizedSession
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

TRACE_ENDPOINT = "https://telemetry.googleapis.com/v1/traces"


def serve(app, local_url):
    service = os.environ.get("K_SERVICE")  # Cloud Run sets this to the name of the service
    if service:
        start_tracing(service)
        # This continues the caller's trace. Without the last argument, every message that goes
        # in or out would get a span of its own.
        app = OpenTelemetryMiddleware(app, exclude_spans=["receive", "send"])
        uvicorn.run(app, host="0.0.0.0", port=int(os.environ["PORT"]))
    else:
        url = urlparse(local_url)
        uvicorn.run(app, host=url.hostname, port=url.port)


def start_tracing(service):
    credentials, project = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    provider = TracerProvider(
        resource=Resource.create({"service.name": service, "gcp.project_id": project}),
        # Cloud Run marks most requests as not worth tracing. We want every question.
        sampler=ALWAYS_ON,
    )
    exporter = OTLPSpanExporter(endpoint=TRACE_ENDPOINT, session=AuthorizedSession(credentials))
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    # Gives every outgoing request a span and passes the trace id along. That covers the calls
    # to the other agents, to Gemini and to MCP Toolbox.
    HTTPXClientInstrumentor().instrument()


def current_trace_id():
    """The id to search for in Cloud Trace, or None when tracing is off."""
    context = trace.get_current_span().get_span_context()
    return trace.format_trace_id(context.trace_id) if context.is_valid else None
