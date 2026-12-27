"""wick's web: what agents serve in their rooms, for whoever runs hearth to see in their browser.

`http://<name>.localhost` is what an agent serves on port 8000 in their room,
under whatever name they go by now. Browsers send every `*.localhost` to the
machine itself, and this listens on its loopback alone, so it reaches nobody
else. `http://localhost` lists the agents.

Other agents reach it through their own door (`wick.door`), at
`http://<name>.localhost:5810` in their room or `/served/<name>/` there, where
hearth says it's shown to them (`served_from`, `into_room`).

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
from typing import TYPE_CHECKING

import aiohttp
from aiohttp import web

from wick import room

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
            log.info("what agents serve: http://<name>.localhost%s", "" if port == 80 else f":{port}")
            return port
        msg = f"hearth's web couldn't listen on any of {ports}"
        raise OSError(msg)

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()

    def named(self, request: web.Request) -> str | None:
        """The agent a request is for, by its host: `<name>.localhost`. None for `localhost` itself."""
        host = request.host.rsplit(":", 1)[0] if not request.host.endswith("]") else request.host
        host = host.lower().rstrip(".")
        return host.removesuffix(".localhost") if host.endswith(".localhost") else None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        name = self.named(request)
        if name is None:
            return self.index()
        agent = self.hub.store.agent_named(name)
        if agent is None or agent.id not in self.hub.reachable():
            return page(404, f"Nobody here goes by {name}", "No agent of hearth's goes by that name now.")
        assert self.session is not None
        return await into_room(self.session, request, agent.id, agent.name, str(request.rel_url))

    def index(self) -> web.Response:
        agents = [a for a in self.hub.store.agents(living=True) if a.id in self.hub.reachable()]
        items = "".join(
            f'<li><a href="{html.escape(url)}">{html.escape(a.name)}</a></li>'
            for a in agents
            if (url := self.hub.web_url(a.name))
        )
        return page(
            200,
            "hearth",
            "What each agent serves on port 8000 in their room, while it's awake."
            + (f"<ul>{items}</ul>" if items else "<p>No agents yet.</p>"),
            escape=False,
        )


VISITOR = "X-Hearth-Visitor"
"""Who's asking, as what an agent serves is told it: whoever it's shown to, by the name they go by."""


def served_from(request: web.Request) -> tuple[str, str] | None:
    """Whose served things a request through an agent's door is for, and what it asks of them: by its host,
    `<name>.localhost`, or by its path, `/served/<name>/…`, for what doesn't take that host. None for hearth itself."""
    host = request.host.rsplit(":", 1)[0].lower().rstrip(".")
    if host.endswith(".localhost") and host != "localhost":
        return host.removesuffix(".localhost"), str(request.rel_url)
    path = request.rel_url.raw_path
    if not path.startswith("/served/"):
        return None
    name, _, rest = path.removeprefix("/served/").partition("/")
    query = request.rel_url.raw_query_string
    return name, "/" + rest + (f"?{query}" if query else "")


async def into_room(
    session: aiohttp.ClientSession,
    request: web.Request,
    agent_id: int,
    name: str,
    path: str,
    *,
    visitor: str | None = None,
) -> web.StreamResponse:
    """Pass a request on to what an agent serves on port 8000 in their room, websockets too, saying who asks, if it's
    someone it's shown to."""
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
    target = f"http://127.0.0.1:{port}{path}"
    try:
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return await websocket(session, request, target.replace("http://", "ws://", 1), headers)
        return await passed_on(session, request, target, headers)
    except aiohttp.ClientConnectionError:
        return page(
            502, f"Nothing serves in {name}'s room", "Their room is awake, but nothing in it listens on port 8000."
        )


async def passed_on(
    session: aiohttp.ClientSession, request: web.Request, target: str, headers: dict[str, str]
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
            headers={k: v for k, v in upstream.headers.items() if k.lower() not in HOP_BY_HOP},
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


def page(status: int, title: str, body: str, *, escape: bool = True) -> web.Response:
    said = f"<p>{html.escape(body, quote=False)}</p>" if escape else body
    titled = html.escape(title, quote=False)
    return web.Response(
        status=status,
        content_type="text/html",
        text=f"<!doctype html><meta charset=utf-8><title>{titled}</title>"
        f'<body style="font-family:sans-serif;max-width:40em;margin:3em auto"><h1>{titled}</h1>{said}',
    )
