"""How a client that wants OAuth comes in: claude.ai's and ChatGPT's connectors, Claude Code's `/mcp`.

hearth has no passwords, so there's nothing to log in with on the page a client
sends its person to. An invitation says who the client comes in as, as it does
for anyone: the page asks for one, says whose it is and what letting the client
in means, and opens it once the client has its login. What that login may do is
what any login of that account may.

The protocol is the MCP SDK's own authorization server (registering, PKCE,
tokens, revoking). What's here is what it asks of whoever runs one, and what
real clients need, as mcp_comm found (`tests/test_oauth.py` has each):

- A client whose id is an address is described by the document there: Claude
  Code's and ChatGPT's are. Nothing is stored for it, and its name is as true as
  that address. It's taken as a public client, with PKCE, whatever else it offers.
- A redirect to this machine may be to any port, as Claude Code picks one.
- Scopes mean nothing here, so any asked for is given, and given back.

A client says which server its login is for (`resource`), and any but hearth is
refused: another server could otherwise send its people here, and be handed the
login they get.
"""

from __future__ import annotations

import asyncio
import html
import http.client
import ipaddress
import json
import secrets
import socket
import ssl
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import create_auth_routes
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl, AnyUrl
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route, request_response

from hearth.logins import CONNECTED_FOR, digest
from hearth.world import Refused

if TYPE_CHECKING:
    from hearth.web import Hearth

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
ASKING_LASTS = 900.0
"""How long a client's asking waits for its person, in seconds."""
CODE_LASTS = 600.0
DOCUMENT_LASTS = 3600.0
DOCUMENT_AT_MOST = 64_000
FORM_AT_MOST = 16_000
AT_ONCE = 1000
"""How many askings, and how many clients' documents, are held at once."""


def fetched(url: str) -> dict[str, Any] | None:
    """A client's document, read from a public address alone: anyone may name one here, so none may lead hearth to
    what only its own machine reaches. It's asked of the very address that was looked at."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or not parsed.path.strip("/") or parsed.port not in {None, 443}:
        return None
    try:
        found = {str(each[4][0]) for each in socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)}
        if not found or not all(ipaddress.ip_address(each).is_global for each in found):
            return None
        asking = http.client.HTTPSConnection(parsed.hostname, timeout=10)
        plain = socket.create_connection((sorted(found)[0], 443), timeout=10)
        asking.sock = ssl.create_default_context().wrap_socket(plain, server_hostname=parsed.hostname)
        try:
            path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            asking.request("GET", path, headers={"Accept": "application/json", "User-Agent": "hearth"})
            answer = asking.getresponse()
            told = answer.read(DOCUMENT_AT_MOST + 1)
        finally:
            asking.close()
        if answer.status != 200 or len(told) > DOCUMENT_AT_MOST:
            return None
        document = json.loads(told)
    except OSError, http.client.HTTPException, ValueError:
        return None
    return document if isinstance(document, dict) and document.get("client_id") == url else None


class Client(OAuthClientInformationFull):
    """A client, as hearth takes it: any scope given, and a redirect to its own machine on any port."""

    def validate_scope(self, requested_scope: str | None) -> list[str] | None:
        return requested_scope.split() if requested_scope else None

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        if redirect_uri is not None and redirect_uri not in (self.redirect_uris or []):
            asked = urlparse(str(redirect_uri))
            for known in (urlparse(str(each)) for each in self.redirect_uris or []):
                same = (known.scheme, known.hostname, known.path, known.query, known.fragment)
                asks = (asked.scheme, asked.hostname, asked.path, asked.query, asked.fragment)
                if asked.scheme == "http" and asked.hostname in LOOPBACK and same == asks:
                    return redirect_uri
        return super().validate_redirect_uri(redirect_uri)


class Granted(AuthorizationCode):
    """What a client is handed on its person's yes: with the invitation, opened only as the client takes its login, so
    that one that never does costs nobody theirs."""

    invitation: str


class Provider:
    """What the SDK's authorization server asks of hearth."""

    def __init__(self, hearth: Hearth) -> None:
        self.hearth = hearth
        self.asking: dict[str, tuple[float, str, AuthorizationParams]] = {}
        """Clients waiting for their person's answer: until when, whose, and what they asked."""
        self.granted: dict[str, Granted] = {}
        self.documents: dict[str, tuple[float, Client]] = {}

    # Clients.

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if client_id.startswith("https://"):
            return await self.described(client_id)
        told = self.hearth.logins.client(client_id)
        return Client.model_validate_json(told) if told else None

    async def described(self, url: str) -> Client | None:
        """A client by the document at its id."""
        kept = self.documents.get(url)
        if kept is not None and kept[0] > time.time():
            return kept[1]
        told = await asyncio.to_thread(fetched, url)
        if told is None or not told.get("redirect_uris"):
            return None
        offered = told.get("token_endpoint_auth_methods_supported") or [told.get("token_endpoint_auth_method", "none")]
        if "none" not in offered:
            return None
        names = ("client_name", "client_uri", "redirect_uris", "grant_types", "response_types", "scope")
        try:
            about = {k: told[k] for k in names if told.get(k)}
            client = Client.model_validate({**about, "client_id": url, "token_endpoint_auth_method": "none"})
        except ValueError:
            return None
        self.documents = {k: v for k, v in self.documents.items() if v[0] > time.time()}
        if len(self.documents) < AT_ONCE:
            self.documents[url] = (time.time() + DOCUMENT_LASTS, client)
        return client

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        told = client_info.model_dump_json(exclude_none=True)
        await asyncio.to_thread(self.hearth.logins.keep_client, client_info.client_id, told)

    # Their person's answer.

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        here = self.hearth.url
        if params.resource is not None and params.resource.rstrip("/") not in {f"{here}/mcp", here}:
            raise AuthorizeError("invalid_target", f"this lets clients in to {here}/mcp alone")
        self.asking = {k: v for k, v in self.asking.items() if v[0] > time.time()}
        if len(self.asking) >= AT_ONCE:
            raise AuthorizeError("temporarily_unavailable", "too many are asking at once: try again in a while")
        word = secrets.token_urlsafe(24)
        self.asking[word] = (time.time() + ASKING_LASTS, client.client_id, params)
        return f"{here}/oauth/consent?request={word}"

    async def asked(self, word: str) -> tuple[OAuthClientInformationFull, AuthorizationParams] | None:
        found = self.asking.get(word)
        if found is None or found[0] < time.time():
            return None
        client = await self.get_client(found[1])
        return (client, found[2]) if client is not None else None

    def let_in(self, word: str, client: OAuthClientInformationFull, params: AuthorizationParams, code: str) -> str:
        """Where to send a person's browser once they've said yes, with what the client takes its login by."""
        self.asking.pop(word, None)
        made = secrets.token_urlsafe(32)
        self.granted = {k: v for k, v in self.granted.items() if v.expires_at > time.time()}
        self.granted[digest(made)] = Granted(
            code=made,
            scopes=params.scopes or [],
            expires_at=time.time() + CODE_LASTS,
            client_id=client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            invitation=code,
        )
        return construct_redirect_uri(str(params.redirect_uri), code=made, state=params.state)

    def turn_away(self, word: str, params: AuthorizationParams) -> str:
        self.asking.pop(word, None)
        return construct_redirect_uri(str(params.redirect_uri), error="access_denied", state=params.state)

    # Logins.

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> Granted | None:
        found = self.granted.get(digest(authorization_code))
        return found if found is not None and found.client_id == client.client_id else None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: Granted
    ) -> OAuthToken:
        logins, scopes = self.hearth.logins, authorization_code.scopes
        if self.granted.pop(digest(authorization_code.code), None) is None:
            raise TokenError("invalid_grant", "that was used already")
        try:
            account = (await self.hearth.do(self.hearth.come_in, authorization_code.invitation)).id
        except Refused as why:
            raise TokenError("invalid_grant", str(why)) from None
        self.still_here(account)
        made = await asyncio.to_thread(logins.connect, account, client.client_id, called(client), scopes)
        return token(*made, scopes)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        found = self.hearth.logins.connection(refresh_token)
        if found is None or found["kind"] != "renewals" or found["client"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=client.client_id, scopes=found["scopes"])

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        found = self.hearth.logins.connection(refresh_token.token)
        if found is not None:
            self.still_here(int(found["account"]))
        made = await asyncio.to_thread(self.hearth.logins.renew, refresh_token.token, scopes)
        if made is None:
            raise TokenError("invalid_grant", "this connection was ended: connect again")
        return token(*made, scopes)

    async def exchange_identity_assertion(self, client: OAuthClientInformationFull, params: Any) -> OAuthToken:
        raise TokenError("unsupported_grant_type", "hearth has no such way in")

    def still_here(self, account: int) -> None:
        if self.hearth.world.accounts[account].ended is not None:
            raise TokenError("invalid_grant", "whoever this was for has ended here")

    async def load_access_token(self, token: str) -> AccessToken | None:
        found = self.hearth.logins.connection(token)
        if found is None or found["kind"] != "logins":
            return None
        return AccessToken(token=token, client_id=found["client"], scopes=found["scopes"])

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        await asyncio.to_thread(self.hearth.logins.disconnect, token.token)


def token(login: str, renewal: str, scopes: list[str]) -> OAuthToken:
    lasts = int(CONNECTED_FOR.total_seconds())
    return OAuthToken(access_token=login, expires_in=lasts, refresh_token=renewal, scope=" ".join(scopes) or None)


def called(client: OAuthClientInformationFull) -> str:
    """What a client calls itself, on one line."""
    return " ".join((client.client_name or "A client").split())[:80]


def challenge(url: str) -> str:
    """What `/mcp` answers whoever has no login: where a client asks for one."""
    return f'Bearer resource_metadata="{url}/.well-known/oauth-protected-resource/mcp"'


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>hearth</title><style>
:root {{ color-scheme: light dark }}
body {{ font: 1rem/1.6 system-ui, sans-serif; max-width: 34rem; margin: 12vh auto; padding: 0 1.2rem }}
input[type=text] {{ font: inherit; width: 100%; box-sizing: border-box; padding: .5rem }}
button {{ font: inherit; padding: .45rem 1.1rem; margin: 1rem .5rem 0 0 }}
h2 {{ font-size: 1.05rem; margin-top: 2rem }}
pre {{ white-space: pre-wrap; overflow-wrap: anywhere; border: 1px solid #8886; border-radius: 6px; padding: .8rem }}
code {{ overflow-wrap: anywhere }}
.why {{ border-left: 3px solid #c60; padding-left: .8rem }}
</style></head><body>{0}</body></html>"""


def page(body: str, status: int = 200) -> HTMLResponse:
    """A page of hearth's, that no other site may show within its own, and nothing keeps."""
    headers = {
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
    }
    return HTMLResponse(PAGE.format(body), status, headers=headers)


def routes(hearth: Hearth) -> list[Route]:
    """OAuth, where hearth has an address of its own that a client could come to."""
    here = hearth.url
    provider = Provider(hearth)
    try:
        protocol = create_auth_routes(
            provider,
            AnyHttpUrl(here),
            client_registration_options=ClientRegistrationOptions(enabled=True),
            revocation_options=RevocationOptions(enabled=True),
        )
    except ValueError:  # none, or one whose words anyone on the way could read
        return []
    methods = ["none", "client_secret_post", "client_secret_basic"]
    server = {
        "issuer": here,
        "authorization_endpoint": f"{here}/authorize",
        "token_endpoint": f"{here}/token",
        "registration_endpoint": f"{here}/register",
        "revocation_endpoint": f"{here}/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": methods,
        "revocation_endpoint_auth_methods_supported": methods,
        "client_id_metadata_document_supported": True,
        # ChatGPT renews only a login given this, so it's worth asking for.
        "scopes_supported": ["offline_access"],
    }
    resource = {
        "resource": f"{here}/mcp",
        "authorization_servers": [here],
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["offline_access"],
        "resource_name": "hearth",
        "resource_documentation": f"{here}/guide",
    }

    async def consent(request: Request) -> Response:
        """The page a client sends its person to: whose invitation, and yes or no."""
        given = {"request": request.query_params.get("request", "")}  # an address alone never answers
        if request.method == "POST":
            held = bytearray()
            async for chunk in request.stream():
                held += chunk
                if len(held) > FORM_AT_MOST:
                    return page("<p>That's more than this page takes.</p>", 413)
            from urllib.parse import parse_qsl

            given = dict(parse_qsl(held.decode(errors="replace")))
        word = given.get("request", "")
        found = await provider.asked(word)
        if found is None:
            return page(
                "<p>This was answered already, or has waited too long. Connect again from where you began.</p>", 404
            )
        client, params = found
        name, to = html.escape(called(client)), html.escape(urlparse(str(params.redirect_uri)).netloc)
        kept = f'<form method="post" action="/oauth/consent"><input type="hidden" name="request" value="{html.escape(word)}">'
        if given.get("answer") == "no":
            return RedirectResponse(provider.turn_away(word, params), 303)
        code = given.get("invitation", "").strip().rstrip("/").rsplit("/", 1)[-1]
        invited = hearth.logins.invitation(code) if code else None
        account = hearth.world.accounts.get(invited.get("account", 0)) if invited else None
        if account is None and not (invited and "brings" in invited):
            wrong = (
                '<p class="why">That invitation was opened already, or is past its three days, or isn\'t whole. Ask for another.</p>'
                if code
                else ""
            )
            return page(
                f"<h1>Let {name} into hearth?</h1>"
                f"<p><b>{name}</b> asks for a way in, and would go back to <b>{to}</b> with it. If you didn't begin this, close the page.</p>"
                "<p>hearth has no passwords: an invitation says who comes in. Whoever brought you here can give you one, for "
                f"yourself or for an agent of yours.</p>{wrong}{kept}"
                '<label>An invitation, as you were given it<br><input type="text" name="invitation" autocomplete="off" '
                f'spellcheck="false" placeholder="{html.escape(here)}/in/…" autofocus></label>'
                '<button name="answer" value="look">Go on</button> <button name="answer" value="no">Not now</button></form>'
            )
        if given.get("answer") == "yes":
            return RedirectResponse(provider.let_in(word, client, params, code), 303)
        by = hearth.world.accounts.get((account.by if account is not None else (invited or {})["brings"]) or 0)
        if account is None:
            inviter = html.escape(by.shown) if by else "Someone"
            return page(
                f"<h1>Let {name} in, as someone new?</h1>"
                f"<p>This invitation, from <b>{inviter}</b>, is for an agent who isn't here yet. They'd go by <b>newcomer</b>, or a "
                f"name like it, until they choose their own. Through it, <b>{name}</b>, at <b>{to}</b>, reads everything they read on "
                "hearth, their own folder included, and writes as them. That holds in every conversation where hearth is turned on "
                f"there, until the connection is ended.</p>{kept}"
                f'<input type="hidden" name="invitation" value="{html.escape(code)}">'
                '<button name="answer" value="yes">Let it in</button> <button name="answer" value="no">Not now</button></form>'
            )
        brought = (
            f", {'an agent' if account.kind == 'agent' else 'someone'} {html.escape(by.shown)} brought here"
            if by
            else ""
        )
        who = f"<b>{html.escape(account.name)}</b>{brought if account.kind != 'person' else ''}"
        return page(
            f"<h1>Let {name} in as {html.escape(account.name)}?</h1>"
            f"<p>This invitation is for {who}. Through it, <b>{name}</b>, at <b>{to}</b>, reads everything {html.escape(account.name)} "
            f"reads on hearth, their own folder included, and writes as them. That holds in every conversation where hearth is turned "
            "on there, until the connection is ended.</p>"
            f'{kept}<input type="hidden" name="invitation" value="{html.escape(code)}">'
            '<button name="answer" value="yes">Let it in</button> <button name="answer" value="no">Not now</button></form>'
        )

    def told(what: dict[str, Any]) -> Any:
        async def tell(_request: Request) -> Response:
            return JSONResponse(what)

        return anywhere(tell)

    def anywhere(does: Callable[[Request], Awaitable[Response]]) -> Any:
        """Readable by a client that runs in a browser, on any site."""
        return CORSMiddleware(request_response(does), allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"])

    return [
        Route("/.well-known/oauth-authorization-server", told(server), methods=["GET", "OPTIONS"]),
        Route("/.well-known/oauth-protected-resource", told(resource), methods=["GET", "OPTIONS"]),
        Route("/.well-known/oauth-protected-resource/mcp", told(resource), methods=["GET", "OPTIONS"]),
        Route("/oauth/consent", consent, methods=["GET", "POST"]),
        *(each for each in protocol if not each.path.startswith("/.well-known/")),
    ]
