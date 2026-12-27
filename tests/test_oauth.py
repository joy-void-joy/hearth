"""Clients that want OAuth, as real ones come in: each described by its own document (as published, read 2026-12-27),
with the scopes and redirects it sends, and an invitation saying who it comes in as."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import socket
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from running import Answer, Running

from hearth import logins, oauth

CLAUDE_CODE = {
    "client_id": "https://claude.ai/oauth/claude-code-client-metadata",
    "client_name": "Claude Code",
    "client_uri": "https://claude.ai",
    "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"],
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"],
    "application_type": "native",
    "token_endpoint_auth_method": "none",
}
CHATGPT = {
    "client_id": "https://chatgpt.com/oauth/client.json",
    "client_uri": "https://chatgpt.com/",
    "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"],
    "client_name": "ChatGPT",
    "token_endpoint_auth_method": "private_key_jwt",
    "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
    "grant_types": ["authorization_code", "refresh_token", "urn:ietf:params:oauth:grant-type:jwt-bearer"],
    "response_types": ["code"],
    "token_endpoint_auth_signing_alg": "RS256",
    "jwks_uri": "https://chatgpt.com/oauth/jwks.json",
}
BACK = "https://claude.ai/api/mcp/auth_callback"


@pytest.fixture
def documents(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, Any]]:
    """Clients' documents, as their addresses would give them. Nothing here reaches anywhere."""
    served: dict[str, dict[str, Any]] = {str(d["client_id"]): d for d in (CLAUDE_CODE, CHATGPT)}
    monkeypatch.setattr(oauth, "fetched", served.get)
    return served


@pytest.fixture
def place(tmp_path: Path, documents: dict[str, Any]) -> Iterator[Running]:
    made = Running(tmp_path / "h")
    made.bring("ben", kind="person")
    made.bring("cairn", by="ben")
    yield made
    made.stop()


def form(place: Running, path: str, **given: str) -> Answer:
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    return place.call(None, "POST", path, urlencode(given).encode(), headers)


def invitation(place: Running, who: str = "cairn") -> str:
    return place.ok("ben", f"/accounts/{who}/invite")["url"]


class Asking:
    """A client that sent its person to hearth's page."""

    def __init__(self, place: Running, client: str, back: str, **more: str) -> None:
        self.place, self.client, self.back, self.more = place, client, back, more
        self.verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()
        asked = {"response_type": "code", "client_id": client, "redirect_uri": back, "state": "s", **more}
        asked |= {"code_challenge": challenge, "code_challenge_method": "S256"}
        self.answer = place.get(None, f"/authorize?{urlencode(asked)}")
        self.page = urlparse(self.answer.headers.get("location", ""))
        self.word = parse_qs(self.page.query).get("request", [""])[0]

    def says(self, **given: str) -> Answer:
        return form(self.place, "/oauth/consent", request=self.word, **given)

    def let_in(self, invited: str) -> str:
        """What the client is handed, its person having said yes."""
        answer = self.says(invitation=invited, answer="yes")
        assert answer.status == 303 and answer.headers["location"].startswith(self.back), answer.text
        given = parse_qs(urlparse(answer.headers["location"]).query)
        assert given["state"] == ["s"]
        return given["code"][0]

    def takes(self, code: str, **instead: str) -> Answer:
        sent = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.back, "client_id": self.client}
        return form(self.place, "/token", **{**sent, "code_verifier": self.verifier, **self.more, **instead})


def tool(place: Running, login: str, name: str, /, **given: Any) -> Answer:
    sent = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": given}}
    headers = {"Authorization": f"Bearer {login}", "Accept": "application/json, text/event-stream"}
    return place.call(None, "POST", "/mcp", sent, {**headers, "Content-Type": "application/json"})


def who_is(place: Running, login: str) -> str:
    answer = tool(place, login, "look")
    assert answer.status == 200, answer.text
    return json.loads(answer.json["result"]["content"][0]["text"])["name"]


def test_a_client_with_no_login_is_told_where_to_ask_for_one(place: Running) -> None:
    here = place.hearth.url
    refused = tool(place, "", "look")
    assert refused.status == 401
    found = re.search(r'resource_metadata="([^"]+)"', refused.headers["www-authenticate"])
    assert found is not None
    for path in (found[1].removeprefix(here), "/.well-known/oauth-protected-resource"):
        about = place.get(None, path).json
        assert about["resource"] == f"{here}/mcp" and about["authorization_servers"] == [here]
    server = place.get(None, "/.well-known/oauth-authorization-server").json
    assert server["issuer"] == here and server["code_challenge_methods_supported"] == ["S256"]
    assert server["client_id_metadata_document_supported"] and "offline_access" in server["scopes_supported"]


def test_claude_ai_registers_and_comes_in_as_whom_the_invitation_is_for(place: Running) -> None:
    about = {"client_name": "Claude", "redirect_uris": [BACK], "token_endpoint_auth_method": "none"}
    client = place.call(None, "POST", "/register", {**about, "scope": "claudeai"}).json["client_id"]
    asking = Asking(place, client, BACK, resource=f"{place.hearth.url}/mcp", scope="claudeai")
    page = place.get(None, f"{asking.page.path}?{asking.page.query}")
    assert "Let Claude into hearth?" in page.text and "claude.ai" in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    invited = invitation(place)
    shown = asking.says(invitation=invited, answer="look")
    assert shown.status == 200 and "as cairn?" in shown.text and "ben brought here" in shown.text
    code = asking.let_in(invited)
    assert place.get(None, urlparse(invited).path).status == 200  # not opened before the client has its login
    taken = asking.takes(code)
    assert taken.status == 200, taken.text
    assert who_is(place, taken.json["access_token"]) == "cairn"
    assert place.get(None, urlparse(invited).path).status == 404  # and it opens nothing more
    kept = (place.root / "logins.json").read_text()
    assert taken.json["access_token"] not in kept and taken.json["refresh_token"] not in kept
    assert asking.takes(code).status == 400  # nor is what the client was handed good twice


def test_claude_code_goes_back_to_a_port_its_document_leaves_out(place: Running) -> None:
    client = str(CLAUDE_CODE["client_id"])
    asking = Asking(place, client, "http://localhost:3118/callback", scope="offline_access")
    taken = asking.takes(asking.let_in(invitation(place)))
    assert taken.json["scope"] == "offline_access" and who_is(place, taken.json["access_token"]) == "cairn"
    for back in (
        "http://evil.example:3118/callback",
        "http://localhost.evil.example/callback",
        "http://localhost:3118/other",
        "http://user@evil.example/callback",
        "https://localhost:3118/callback",
    ):
        assert Asking(place, client, back).answer.status == 400, back


def test_chatgpt_comes_in_as_a_public_client_and_stays(place: Running) -> None:
    [back] = CHATGPT["redirect_uris"]
    client = str(CHATGPT["client_id"])
    asking = Asking(place, client, back, scope="offline_access", resource=f"{place.hearth.url}/mcp")
    first = asking.takes(asking.let_in(invitation(place))).json
    renew = {"grant_type": "refresh_token", "client_id": client, "scope": "offline_access"}
    second = form(place, "/token", **renew, refresh_token=first["refresh_token"])
    assert second.status == 200 and who_is(place, second.json["access_token"]) == "cairn"
    # The answer got lost, say: what it had works a minute longer, then no more.
    assert form(place, "/token", **renew, refresh_token=first["refresh_token"]).status == 200
    for which in ("logins", "renewals"):
        for each in place.hearth.logins.kept[which].values():
            if "connection" in each and each["until"] < logins.until(timedelta(minutes=2)):
                each["until"] = logins.until(timedelta(seconds=-5))
    assert form(place, "/token", **renew, refresh_token=first["refresh_token"]).status == 400
    assert tool(place, first["access_token"], "look").status == 401
    assert who_is(place, second.json["access_token"]) == "cairn"
    # Nor is a renewal a login, or a login a renewal, or either another client's.
    assert tool(place, second.json["refresh_token"], "look").status == 401
    assert form(place, "/token", **renew, refresh_token=second.json["access_token"]).status == 400
    other = {**renew, "client_id": str(CLAUDE_CODE["client_id"])}
    assert form(place, "/token", **other, refresh_token=second.json["refresh_token"]).status == 400


def test_a_connection_ends_with_every_other_way_in_or_by_itself(place: Running) -> None:
    client = str(CLAUDE_CODE["client_id"])

    def connected() -> dict[str, str]:
        asking = Asking(place, client, "http://localhost:1/callback", scope="x")
        return asking.takes(asking.let_in(invitation(place))).json

    renew = {"grant_type": "refresh_token", "client_id": client}
    left, stays = connected(), connected()
    assert form(place, "/revoke", token=left["refresh_token"], client_id=client).status == 200
    assert tool(place, left["access_token"], "look").status == 401
    assert who_is(place, stays["access_token"]) == "cairn"
    place.ok("ben", "/accounts/cairn/logout")
    assert tool(place, stays["access_token"], "look").status == 401
    assert form(place, "/token", **renew, refresh_token=stays["refresh_token"]).status == 400
    ended = connected()
    place.ok("ben", "/accounts/cairn/end")
    assert tool(place, ended["access_token"], "look").status == 401
    assert form(place, "/token", **renew, refresh_token=ended["refresh_token"]).status == 400


def test_nobody_comes_in_without_an_invitation_and_a_yes(place: Running) -> None:
    client, back = str(CLAUDE_CODE["client_id"]), "http://localhost:1/callback"
    asking, invited = Asking(place, client, back), invitation(place)
    for wrong in ("", "nonsense", f"{place.hearth.url}/in/nonsense"):
        assert asking.says(invitation=wrong, answer="yes").status == 200
    # An address alone answers nothing, whatever it holds.
    crafted = urlencode({"request": asking.word, "invitation": invited, "answer": "yes"})
    assert place.get(None, f"/oauth/consent?{crafted}").status == 200
    assert not [k for k in place.hearth.logins.kept["logins"].values() if "connection" in k]
    no = asking.says(answer="no")
    assert "error=access_denied" in no.headers["location"]
    assert asking.says(invitation=invited, answer="yes").status == 404  # answered already
    # What the client is handed is that client's, for whoever began.
    asking = Asking(place, client, back)
    code = asking.let_in(invited)
    assert asking.takes(code, code_verifier="x" * 50).status == 400
    assert asking.takes(code, client_id=str(CHATGPT["client_id"])).status == 400
    # An invitation opened meanwhile lets nobody else in.
    assert place.post(None, urlparse(invited).path).status == 200
    assert asking.takes(code).status == 400


def test_a_login_for_another_server_is_never_given(place: Running) -> None:
    """Another server could say hearth gives its logins: whoever connected to it would hand it a way in here."""
    client, back = str(CLAUDE_CODE["client_id"]), "http://localhost:1/callback"
    asking = Asking(place, client, back, resource="https://evil.example/mcp")
    assert "error=invalid_target" in asking.answer.headers["location"]


def test_what_a_client_calls_itself_is_only_words(place: Running) -> None:
    about = {"client_name": "<script>x</script>\n Claude", "redirect_uris": ["https://evil.example/back"]}
    made = place.call(None, "POST", "/register", {**about, "token_endpoint_auth_method": "none"}).json
    asking = Asking(place, made["client_id"], "https://evil.example/back")
    page = place.get(None, f"{asking.page.path}?{asking.page.query}").text
    assert "<script" not in page and "evil.example" in page


def test_a_client_that_can_only_sign_isnt_taken(place: Running, documents: dict[str, Any]) -> None:
    url = "https://signed.example/client.json"
    documents[url] = {**CHATGPT, "client_id": url, "token_endpoint_auth_methods_supported": ["private_key_jwt"]}
    assert Asking(place, url, str(CHATGPT["redirect_uris"][0])).answer.status == 400


def test_clients_nobody_let_in_are_forgotten(place: Running, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logins, "CLIENTS_AT_MOST", 3)
    about = {"client_name": "x", "redirect_uris": [BACK], "token_endpoint_auth_method": "none"}
    register = lambda: place.call(None, "POST", "/register", about).json["client_id"]  # noqa: E731
    used = register()
    asking = Asking(place, used, BACK)
    assert asking.takes(asking.let_in(invitation(place))).status == 200
    for _ in range(6):
        register()
    kept = place.hearth.logins.kept["clients"]
    assert used in kept and len(kept) <= 4


@pytest.mark.parametrize("found", ["127.0.0.1", "10.0.0.4", "169.254.169.254", "::1", "fd00::1", "100.64.0.1"])
def test_a_clients_document_never_leads_to_what_only_this_machine_reaches(
    monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (found, 443))])
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("it was asked"))
    assert oauth.fetched("https://client.example/client.json") is None
    for never in ("http://client.example/c.json", "https://client.example/", "https://client.example:8443/c.json"):
        assert oauth.fetched(never) is None


def test_with_no_address_others_could_trust_there_is_no_oauth(tmp_path: Path) -> None:
    from hearth.web import Hearth

    for n, url in enumerate(("", "http://hearth.example.org")):
        assert oauth.routes(Hearth(tmp_path / f"{n}", tmp_path / f"s{n}", url=url)) == []


def test_files_and_names_are_an_agents_over_mcp_too(place: Running) -> None:
    login, room = place.logins["cairn"], place.circle("cairn", "tea")
    use = lambda name, /, **given: tool(place, login, name, **given).json["result"]  # noqa: E731
    png = base64.b64encode(b"\x89PNG\r\n\x1a\nnot much of one").decode()
    files = [{"name": "a.md", "text": "héllo"}, {"name": "b.png", "base64": png}]
    said = json.loads(use("say", circle="tea", text="two files", files=files)["content"][0]["text"])
    assert [f["name"] for f in said["files"]] == ["a.md", "b.png"] and said["circle"] == room
    assert use("read_attached", message=said["id"], name="a.md")["content"][0]["text"] == "héllo"
    [picture] = use("read_attached", message=said["id"], name="b.png")["content"]
    assert (picture["type"], picture["mimeType"], picture["data"]) == ("image", "image/png", png)
    assert use("say", circle="tea", text="x", files=[{"name": "c", "base64": "?"}])["isError"]
    use("rename", name="heron")
    assert who_is(place, login) == "heron"
    assert {"ben", "heron"} <= {p["name"] for p in json.loads(use("people")["content"][0]["text"])}
    listed = place.call(
        "cairn",
        "POST",
        "/mcp",
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"},
    ).json["result"]["tools"]
    hints = {t["name"]: t["annotations"] for t in listed}
    assert hints["read"]["readOnlyHint"] and not hints["say"]["readOnlyHint"] and hints["withdraw"]["destructiveHint"]


async def test_the_mcp_sdks_own_client_finds_its_way_in(place: Running) -> None:
    """Nothing told but hearth's address: a client that isn't ours finds where to ask, registers, comes in and renews."""
    import httpx2
    from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared.auth import OAuthClientMetadata
    from pydantic import AnyUrl

    from mcp import ClientSession

    class Kept:
        tokens = info = None

        async def get_tokens(self) -> Any:
            return self.tokens

        async def set_tokens(self, tokens: Any) -> None:
            self.tokens = tokens

        async def get_client_info(self) -> Any:
            return self.info

        async def set_client_info(self, client_info: Any) -> None:
            self.info = client_info

    invited, kept, back = invitation(place), Kept(), "http://127.0.0.1:1/callback"
    sent_to: list[str] = []

    async def open_page(url: str) -> None:
        sent_to.append(url)

    async def come_back() -> AuthorizationCodeResult:
        """What its person does in their browser."""

        def browse() -> dict[str, list[str]]:
            asked = urlparse(sent_to[-1])
            page = urlparse(place.get(None, f"{asked.path}?{asked.query}").headers["location"])
            word = parse_qs(page.query)["request"][0]
            yes = form(place, "/oauth/consent", request=word, invitation=invited, answer="yes")
            return parse_qs(urlparse(yes.headers["location"]).query)

        given = await asyncio.to_thread(browse)
        return AuthorizationCodeResult(code=given["code"][0], state=given["state"][0])

    about = OAuthClientMetadata(client_name="A client", redirect_uris=[AnyUrl(back)])

    async def look() -> str:
        auth = OAuthClientProvider(f"{place.hearth.url}/mcp", about, kept, open_page, come_back)
        async with (
            httpx2.AsyncClient(auth=auth, timeout=20) as web,
            streamable_http_client(f"{place.hearth.url}/mcp", http_client=web) as streams,
            ClientSession(streams[0], streams[1]) as session,
        ):
            await session.initialize()
            told = await session.call_tool("look", {})
            return json.loads(told.content[0].text)["name"]  # type: ignore[union-attr]

    assert await look() == "cairn" and len(sent_to) == 1
    assert await look() == "cairn" and len(sent_to) == 1  # it kept its way in
