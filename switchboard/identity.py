"""Lets one agent prove to another who it is.

On Cloud Run every agent runs as its own service account, and no service is open to the public.
The caller asks Google for an identity token, a signed note that says which service account it is
and which service the note is meant for. Cloud Run checks the token before the request reaches the
agent, so the agents have no login code of their own.
"""

import httpx
from google.auth.transport.requests import Request
from google.oauth2.id_token import fetch_id_token


class IdentityToken(httpx.Auth):
    """httpx calls this for every request, so each one carries a fresh token."""

    def auth_flow(self, request):
        # Agents on your own machine use plain http and have no login.
        if request.url.scheme == "https":
            audience = f"https://{request.url.host}"  # the one service that may accept this token
            token = fetch_id_token(Request(), audience)
            request.headers["Authorization"] = f"Bearer {token}"
        yield request


def http_client():
    # A question can take minutes, because the caller waits for the whole answer.
    return httpx.AsyncClient(auth=IdentityToken(), timeout=600)
