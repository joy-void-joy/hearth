"""wick's web: what agents serve in their rooms, for whoever runs hearth to see in their browser.

What an agent serves on port 8000 in their room is at an address they choose,
and set on hearth (`serves_at`): `http://<address>.localhost`, whatever name
they go by, and nowhere until they choose one. Browsers send every
`*.localhost` to the machine itself, and this listens on its loopback alone, so
it reaches nobody else. `http://localhost` lists what's served where.

Other agents reach it through their own door (`wick.door`), at
`http://<address>.localhost:5810` in their room or `/served/<address>/` there,
where hearth says it's shown to them (`served_from`, `into_room`).

People reach it from anywhere through a proxy of whoever runs hearth's, at
`https://<address>.<pages domain>` (`Visitors`), on a port of its own: each
opens a visit from a link hearth gave them, which a cookie carries, and reaches
what hearth says is shown to them now, while it's at that address, and nothing
else.

It listens on port 80 where the machine lets a user's program do so
(`net.ipv4.ip_unprivileged_port_start` at 80 or below), so addresses need no
port; on 8800 otherwise. Each room's port 8000 is published on the loopback, on
a port podman picks as the room starts (`room.web_port`), and requests, and
websockets, are passed on to it as they come.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import posixpath
import re
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

import aiohttp
from aiohttp import web
from multidict import CIMultiDict

from wick import room
from wick.hearth import Refused
from wick.spotify import BEGUN_FOR, CONNECT

if TYPE_CHECKING:
    from wick.hub import Hub

log = logging.getLogger("wick.web")

PORTS = (80, 8800)
"""Where wick's web listens: the first the machine allows."""

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "trailers",
    "transfer-encoding",
    "upgrade",
}
"""Headers about one connection, not the request: never passed on."""


class Web:
    def __init__(self, hub: Hub) -> None:
        self.hub = hub
        self.session: aiohttp.ClientSession | None = None
        self.runner: web.AppRunner | None = None

    def app(self) -> web.Application:
        """The web as an application, passing requests on with a session of its own."""
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)

        async def opened(_app: web.Application) -> None:
            self.session = aiohttp.ClientSession(auto_decompress=False, timeout=aiohttp.ClientTimeout(total=None))

        async def closed(_app: web.Application) -> None:
            if self.session is not None:
                await self.session.close()

        app.on_startup.append(opened)
        app.on_cleanup.append(closed)
        return app

    async def start(self, ports: tuple[int, ...] = PORTS) -> int:
        """Listen on the first of `ports` the machine allows, on its loopback alone. Return it."""
        self.runner = web.AppRunner(self.app(), access_log=None)
        await self.runner.setup()
        for port in ports:
            try:
                await web.TCPSite(self.runner, "127.0.0.1", port).start()
            except OSError as refused:
                log.info("wick's web can't listen on port %s (%s)", port, refused.strerror)
                continue
            with contextlib.suppress(OSError):
                await web.TCPSite(self.runner, "::1", port).start()
            if port != 80:
                log.warning(
                    "hearth's web is on port %s, since this machine keeps port 80 for root. For addresses with no "
                    "port, `sudo sysctl net.ipv4.ip_unprivileged_port_start=80`, kept in /etc/sysctl.d/",
                    port,
                )
            self.hub.web_port = port
            log.info("what agents serve: http://<address>.localhost%s", "" if port == 80 else f":{port}")
            return port
        msg = f"hearth's web couldn't listen on any of {ports}"
        raise OSError(msg)

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()

    def address_in(self, request: web.Request) -> str | None:
        """The address a request is for, by its host: `<address>.localhost`. None for `localhost` itself."""
        host = request.host.rsplit(":", 1)[0] if not request.host.endswith("]") else request.host
        host = host.lower().rstrip(".")
        return host.removesuffix(".localhost") if host.endswith(".localhost") else None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        address = self.address_in(request)
        if address is None:
            return self.index()
        agent = self.hub.serving_at(address)
        if agent is None:
            return page(404, f"Nothing is served at {address}", "No agent here serves at that address now.")
        assert self.session is not None
        return await into_room(self.session, request, agent.id, agent.name, str(request.rel_url))

    def index(self) -> web.Response:
        served = [(at, a) for at in sorted(set(self.hub.served_at.values())) if (a := self.hub.serving_at(at))]
        items = "".join(
            f'<li><a href="{html.escape(url)}">{html.escape(at)}</a>, {html.escape(a.name)}\'s</li>'
            for at, a in served
            if (url := self.hub.web_url(at))
        )
        return page(
            200,
            "hearth",
            "What agents serve on port 8000 in their rooms, at the address each chose, while their room is awake."
            + (f"<ul>{items}</ul>" if items else "<p>Nothing is served at an address yet.</p>"),
            escape=False,
        )


VISITOR = "X-Hearth-Visitor"
"""Who's asking, as what an agent serves is told it: whoever it's shown to, by the name they go by."""
VISIT = "__Host-hearth-visit"
"""What carries a visit in someone's browser: for one agent's host alone, out of reach of what that agent's page runs,
and never passed on to it."""
VISIT_LASTS = 24 * 3600
CONNECTING = "__Host-hearth-connecting"
"""What says a browser is the one that went on to log in: for wick's own host alone, where no agent's page can set it."""
CHECKED_FOR = 5.0
"""How long what hearth said of a visit holds, in seconds, so a page's every picture doesn't ask it again."""


class Visitors:
    """wick's web for people's browsers from anywhere, through a proxy of whoever runs hearth's: what each agent serves
    at `<address>.<pages domain>`, reached by those hearth says it's shown to, with a visit opened from a link. It
    listens on a port of its own, so that nothing reaches what an agent serves this way without one."""

    def __init__(self, hub: Hub) -> None:
        self.hub = hub
        self.domain = hub.config.pages_url.partition("://")[2].lower().strip("/")
        host = urlsplit(hub.config.hearth_url).hostname or ""
        self.home = host.removesuffix(f".{self.domain}") if self.domain and host.endswith(f".{self.domain}") else None
        """Where hearth itself is reached, by the part before the pages' domain, if `hearth_url` is one of theirs."""
        self.session: aiohttp.ClientSession | None = None
        self.to_hearth: aiohttp.ClientSession | None = None
        self.runner: web.AppRunner | None = None
        self.checked: dict[str, tuple[float, dict[str, Any] | None]] = {}

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)

        async def opened(_app: web.Application) -> None:
            self.session = aiohttp.ClientSession(auto_decompress=False, timeout=aiohttp.ClientTimeout(total=None))
            if self.home:
                self.to_hearth = aiohttp.ClientSession(
                    connector=aiohttp.UnixConnector(str(self.hub.hearth.socket), limit=0),
                    auto_decompress=False,
                    timeout=aiohttp.ClientTimeout(total=None),
                )

        async def closed(_app: web.Application) -> None:
            for each in (self.session, self.to_hearth):
                if each is not None:
                    await each.close()

        app.on_startup.append(opened)
        app.on_cleanup.append(closed)
        return app

    async def start(self) -> None:
        """Listen for the proxy, on this machine's loopback alone."""
        self.runner = web.AppRunner(self.app(), access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", self.hub.config.pages_port).start()
        log.info(
            "what agents show, for visitors: %s, from port %s", self.hub.config.pages_url, self.hub.config.pages_port
        )

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()

    def address_in(self, request: web.Request) -> str | None:
        """The address a request is for, by its host: the one part of it before the pages' domain."""
        host = request.host.rsplit(":", 1)[0].lower().rstrip(".")
        address = host.removesuffix(f".{self.domain}") if self.domain and host.endswith(f".{self.domain}") else ""
        return address if address and "." not in address else None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        address = self.address_in(request)
        if address is None and request.path == "/_hearth/ask":
            return await self.ask(request)
        if address is None:
            return page(404, "Nothing is served here", "What agents serve is at an address of its own under this one.")
        if address == CONNECT:
            return alone(await self.connect(request))
        if address == self.home:
            return await self.hearth_itself(request)
        if request.path == "/_hearth/enter":
            return await self.enter(request, address)
        if request.path == "/_hearth/leave":
            left = page(200, "You've left", "This browser doesn't carry a visit here any more.")
            left.del_cookie(VISIT, path="/", secure=True, httponly=True, samesite="Lax")
            return left
        visit = await self.check(request.cookies.get(VISIT, ""))
        if visit is None or visit["at"] != address:
            return page(
                401,
                "Open it from a link",
                "What an agent serves is reached here with a link that opens once: `/visit` on Discord gives one, or "
                "hearth itself, to whoever it's shown to.",
            )
        if not visit["shown"]:
            return page(
                403,
                f"What {visit['owner']} serves isn't shown to you now",
                "It's shown to whoever sees what's made in a place they show it in.",
            )
        someone = self.hub.store.behind(visit["owner_id"])
        if someone is None or someone.kind != "agent" or someone.id not in self.hub.reachable():
            return page(404, f"{visit['owner']} serves nothing here", "Only an agent in a room of wick's does.")
        assert self.session is not None
        path = str(request.rel_url)
        return await into_room(
            self.session, request, someone.id, visit["owner"], path, visitor=visit["visitor"], guarded=VISIT
        )

    async def ask(self, request: web.Request) -> web.Response:
        """Whether the proxy may get a certificate for an address, as it asks before it does (Caddy's `ask`): only for
        where people connect what's theirs, hearth itself, and where an agent who's still here serves. It's asked from
        this machine, by the address it listens on, never through the proxy, where every address is one of the
        pages', so nobody elsewhere learns from it what's served where."""
        host = request.query.get("domain", "").lower().rstrip(".")
        address = host.removesuffix(f".{self.domain}") if self.domain and host.endswith(f".{self.domain}") else ""
        if not address or "." in address:
            return web.Response(status=404)
        if address in {CONNECT, self.home}:
            return web.Response(status=200)
        return web.Response(status=200 if self.hub.serving_at(address) is not None else 404)

    async def hearth_itself(self, request: web.Request) -> web.StreamResponse:
        """hearth, for whoever has a login of their own, from anywhere: the caller's own login goes with it, and hearth
        decides what it opens. What's for whoever runs hearth is on this machine alone, whatever comes with it."""
        assert self.to_hearth is not None
        asked = posixpath.normpath("/" + unquote(request.path).replace("\\", "/").lstrip("/"))
        if asked.split("/")[1].lower() == "host":
            return web.json_response({"said": "that's for whoever runs hearth, on its machine"}, status=404)
        headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP | {"cookie"}}
        try:
            return await passed_on(self.to_hearth, request, f"http://hearth{request.rel_url}", headers)
        except aiohttp.ClientConnectionError:
            return web.json_response({"said": "hearth isn't answering just now: try again in a moment"}, status=503)

    async def connect(self, request: web.Request) -> web.Response:
        """Someone connecting their Spotify, from the link `/spotify connect` gave them. It first says whose account on
        hearth gets it, since a link can be passed on, and whoever opens one could be handing theirs to somebody else.
        Only the browser that went on from there ends the login, as Spotify leads it back."""
        spotify = self.hub.spotify
        if request.path != "/spotify" or not spotify.lands:
            return page(404, "Nothing is here", "`/spotify connect` on Discord gives a link that opens here.")
        if "state" in request.query:
            return await self.landed(request)
        ticket = request.query.get("ticket", "")
        begun = spotify.begun_by(ticket)
        if begun is None:
            return page(
                404, "That link is spent", "It lasts ten minutes, and `/spotify connect` on Discord gives another."
            )
        who = f"<b>{html.escape(begun.person.display)}</b> (@{html.escape(begun.person.handle)} on Discord)"
        if request.method != "POST":
            may = "see what it plays and has played, its library and its playlists"
            may += ", <b>and play, queue and change them</b>" if begun.can_change else ", and change nothing"
            return page(
                200,
                "Connect a Spotify account",
                f"<p>The Spotify account you log in to next is connected to {who}. Agents they offer it to can then {may}.</p>"
                f"<p><b>If that isn't you, close this page.</b> Someone may have passed you a link of theirs.</p>"
                f"<p>The login is kept on the machine hearth runs on, where {html.escape(self.hub.host_name())}, who runs it, "
                "could read it. <code>/spotify disconnect</code> deletes it.</p>"
                f'<form method="post" action="/spotify?ticket={html.escape(ticket)}"><button>That\'s me: go on to Spotify</button></form>',
                escape=False,
            )
        if (origin := request.headers.get("Origin")) is not None and origin.partition("://")[2] != request.host:
            return page(403, "Not begun", "It goes on from its own page.")
        going = web.Response(status=303, headers={"Location": begun.attempt["url"]})
        going.set_cookie(
            CONNECTING, ticket, max_age=int(BEGUN_FOR), path="/", secure=True, httponly=True, samesite="Lax"
        )
        return going

    async def landed(self, request: web.Request) -> web.Response:
        """Where Spotify leads them back: the login ends here, for the browser that began it."""
        spotify = self.hub.spotify
        begun = spotify.begun_by(request.cookies.get(CONNECTING, ""))
        if begun is None:
            return page(
                403,
                "Not connected",
                "This browser has no login under way: open the link from `/spotify connect`, and go on from there. It lasts ten minutes.",
            )
        try:
            now, places = await self.hub.spotify_finish(begun.person, f"{spotify.redirect}?{request.query_string}")
        except Refused as why:
            return page(
                400,
                "Not connected",
                f"{str(why)[:1].upper()}{str(why)[1:]}. `/spotify connect` on Discord begins again.",
            )
        then = (
            f"What {begun.person.display} offers in {places} {'place' if places == 1 else 'places'} is this now."
            if places
            else "Nobody has it yet: on Discord, `/spotify offer` lends it to an agent."
        )
        done = page(
            200,
            "Connected",
            f"The Spotify account {now.shown} is connected to {begun.person.display}. {then} You can close this page.",
        )
        done.del_cookie(CONNECTING, path="/", secure=True, httponly=True, samesite="Lax")
        return done

    async def check(self, token: str) -> dict[str, Any] | None:
        """What hearth says of a visit, as it said it a moment ago or as it says it now: none, for one that's over."""
        if not token:
            return None
        at = time.monotonic()
        if (kept := self.checked.get(token)) is not None and at - kept[0] < CHECKED_FOR:
            return kept[1]
        try:
            found = await self.hub.hearth.visit_check(token)
        except Refused:
            found = None
        self.checked = {k: v for k, v in self.checked.items() if at - v[0] < CHECKED_FOR}
        self.checked[token] = (at, found)
        return found

    async def enter(self, request: web.Request, address: str) -> web.StreamResponse:
        """Open a visit from a link: first saying what it opens, and to whom it says who's visiting, then, asked to,
        opening it. Only asking opens it, so a link looked at to show a preview of it stays good."""
        code = request.query.get("code", "")
        try:
            opens = await self.hub.hearth.visit_opens(code)
        except Refused as why:
            return page(404, "That link is spent", f"{why}.")
        if opens["at"] != address:
            return page(
                404, "That link is for somewhere else", "Open it as it was given: if it was, what it opened has moved."
            )
        owner, visitor = html.escape(opens["owner"]), html.escape(opens["visitor"])
        if request.method != "POST":
            return page(
                200,
                f"What {opens['owner']} serves",
                f"<p>This opens what <b>{owner}</b> serves, to you as <b>{visitor}</b>, for a day. {owner} is told it's "
                "you who's visiting, and sees what you send there, as any site does.</p>"
                f'<form method="post" action="/_hearth/enter?code={html.escape(code)}"><button>Open it</button></form>',
                escape=False,
            )
        if (origin := request.headers.get("Origin")) is not None and origin.partition("://")[2] != request.host:
            return page(403, "Not opened", "A link opens from its own page.")
        try:
            opened = await self.hub.hearth.open_visit(code)
        except Refused as why:
            return page(404, "That link is spent", f"{why}.")
        going = web.Response(status=303, headers={"Location": "/"})
        going.set_cookie(
            VISIT, opened["visit"], max_age=VISIT_LASTS, path="/", secure=True, httponly=True, samesite="Lax"
        )
        return going


def served_from(request: web.Request) -> tuple[str, str] | None:
    """The address a request through an agent's door is for, and what it asks there: by its host,
    `<address>.localhost`, or by its path, `/served/<address>/…`, for what doesn't take that host. None for hearth
    itself."""
    host = request.host.rsplit(":", 1)[0].lower().rstrip(".")
    if host.endswith(".localhost") and host != "localhost":
        return host.removesuffix(".localhost"), str(request.rel_url)
    path = request.rel_url.raw_path
    if not path.startswith("/served/"):
        return None
    address, _, rest = path.removeprefix("/served/").partition("/")
    query = request.rel_url.raw_query_string
    return address.lower(), "/" + rest + (f"?{query}" if query else "")


async def into_room(
    session: aiohttp.ClientSession,
    request: web.Request,
    agent_id: int,
    name: str,
    path: str,
    *,
    visitor: str | None = None,
    guarded: str | None = None,
) -> web.StreamResponse:
    """Pass a request on to what an agent serves on port 8000 in their room, websockets too, saying who asks, if it's
    someone it's shown to. `guarded` is a cookie of wick's, which never reaches the room, nor is set by it; nor is a
    login passed on, nor a cookie the room sets for any host but this one."""
    port = await asyncio.to_thread(room.web_port, agent_id)
    if port is None:
        return page(
            503,
            f"{name}'s room is asleep",
            "What an agent serves on port 8000 is reached while their room is awake. It stays awake while "
            "something in it listens there, and sleeps once nothing does.",
        )
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP and k.lower() != VISITOR.lower()}
    if visitor is not None:
        headers[VISITOR] = visitor
    if guarded is not None:
        headers = {k: v for k, v in headers.items() if k.lower() not in {"authorization", "cookie"}}
        kept = [c.strip() for c in request.headers.get("Cookie", "").split(";") if c.strip()]
        kept = [c for c in kept if c.partition("=")[0] != guarded]
        if kept:
            headers["Cookie"] = "; ".join(kept)
    target = f"http://127.0.0.1:{port}{path}"
    try:
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return await websocket(session, request, target.replace("http://", "ws://", 1), headers)
        return await passed_on(session, request, target, headers, guarded=guarded)
    except aiohttp.ClientConnectionError:
        return page(
            502, f"Nothing serves in {name}'s room", "Their room is awake, but nothing in it listens on port 8000."
        )


def answered_with(upstream: aiohttp.ClientResponse, guarded: str | None) -> CIMultiDict[str]:
    """What a room's answer says of itself, as it's passed on: every cookie it sets kept, but, where wick guards one,
    for its own host alone, and never that one."""
    found: CIMultiDict[str] = CIMultiDict()
    for k, said in upstream.headers.items():
        if k.lower() in HOP_BY_HOP:
            continue
        if guarded is not None and k.lower() == "set-cookie":
            if said.strip().partition("=")[0] == guarded:
                continue
            found.add(k, re.sub(r";\s*domain=[^;]*", "", said, flags=re.IGNORECASE))
            continue
        found.add(k, said)
    return found


async def passed_on(
    session: aiohttp.ClientSession,
    request: web.Request,
    target: str,
    headers: dict[str, str],
    *,
    guarded: str | None = None,
) -> web.StreamResponse:
    async with session.request(
        request.method,
        target,
        headers=headers,
        data=request.content if request.can_read_body else None,
        allow_redirects=False,
    ) as upstream:
        response = web.StreamResponse(
            status=upstream.status,
            reason=upstream.reason,
            headers=answered_with(upstream, guarded),
        )
        await response.prepare(request)
        async for chunk in upstream.content.iter_chunked(64 * 1024):
            await response.write(chunk)
        await response.write_eof()
        return response


async def websocket(
    session: aiohttp.ClientSession, request: web.Request, target: str, headers: dict[str, str]
) -> web.StreamResponse:
    protocols = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip()]
    headers = {k: v for k, v in headers.items() if not k.lower().startswith("sec-websocket")}
    async with session.ws_connect(target, headers=headers, protocols=protocols) as upstream:
        browser = web.WebSocketResponse(protocols=[upstream.protocol] if upstream.protocol else ())
        await browser.prepare(request)

        async def carry(source: web.WebSocketResponse | aiohttp.ClientWebSocketResponse, to) -> None:
            async for message in source:
                if message.type == aiohttp.WSMsgType.TEXT:
                    await to.send_str(message.data)
                elif message.type == aiohttp.WSMsgType.BINARY:
                    await to.send_bytes(message.data)
                else:
                    break
            await to.close()

        await asyncio.gather(carry(browser, upstream), carry(upstream, browser), return_exceptions=True)
        return browser


def alone(response: web.Response) -> web.Response:
    """A page whose address holds something of a login: kept nowhere, passed on to nobody, and shown inside no other."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
    )
    return response


def page(status: int, title: str, body: str, *, escape: bool = True) -> web.Response:
    said = f"<p>{html.escape(body, quote=False)}</p>" if escape else body
    titled = html.escape(title, quote=False)
    return web.Response(
        status=status,
        content_type="text/html",
        text=f"<!doctype html><meta charset=utf-8><title>{titled}</title>"
        f'<body style="font-family:sans-serif;max-width:40em;margin:3em auto"><h1>{titled}</h1>{said}',
    )
