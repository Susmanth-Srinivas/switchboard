import httpx

from switchboard import identity


def headers_sent_to(url, monkeypatch):
    monkeypatch.setattr(identity, "fetch_id_token", lambda request, audience: f"for {audience}")
    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    with httpx.Client(transport=transport, auth=identity.IdentityToken()) as client:
        return client.get(url).request.headers


def test_token_is_made_for_the_service_that_gets_it(monkeypatch):
    headers = headers_sent_to("https://verifier-1.run.app/some/path", monkeypatch)
    assert headers["Authorization"] == "Bearer for https://verifier-1.run.app"


def test_no_token_on_your_own_machine(monkeypatch):
    assert "Authorization" not in headers_sent_to("http://127.0.0.1:8001/", monkeypatch)
