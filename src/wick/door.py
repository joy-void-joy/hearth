"""An agent's door to hearth: a socket only their room sees, which passes their calls on with their login.

In the room it's `http://localhost:5810`, for git, curl, or anything else, and
needs no login: whatever comes through is theirs, and the login wick has for them
stays on the machine, where no room reads it. (They can make themselves another
there, as anyone can for their own account.) A login given with a call is left out, so
nobody else's opens anything from here, whoever runs hearth's included.

What another agent serves comes through it too, where hearth says it's shown to
them: `http://<name>.localhost:5810`, or `/served/<name>/` (`wick.web.served_from`).
"""

from __future__ import annotations

import logging
import os
import socket
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiohttp
from aiohttp import web

from wick.web import HOP_BY_HOP, served_from

type Visit = Callable[[web.Request, str, str], Awaitable[web.StreamResponse]]
"""Reaching what another agent serves, by their name, and the path asked of it."""

log = logging.getLogger("wick.door")

SOCKET = "hearth.sock"


def listening(folder: Path, name: str) -> socket.socket:
    """A socket in a folder, however long the folder's path is: the address of one holds some hundred characters, so it's
    named from the folder itself, held open."""
    (folder / name).unlink(missing_ok=True)
    made = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    held = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        made.bind(f"/proc/self/fd/{held}/{name}")
    finally:
        os.close(held)
    return made


class Door:
    def __init__(self, hearth: Path, folder: Path, login: Callable[[], str], visit: Visit | None = None) -> None:
        self.hearth = hearth
        self.folder = folder
        self.login = login
        self.visit = visit
        """Their login as it is now: it changes as they carry on as someone."""
        self.runner: web.AppRunner | None = None
        self.session: aiohttp.ClientSession | None = None

    async def open(self) -> None:
        if self.runner is not None:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        listens = listening(self.folder, SOCKET)
        self.session = aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(str(self.hearth), limit=0),
            timeout=aiohttp.ClientTimeout(total=None),
            auto_decompress=False,
        )
        app = web.Application(client_max_size=0)
        app.router.add_route("*", "/{tail:.*}", self.pass_on)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.SockSite(self.runner, listens).start()

    async def close(self) -> None:
        runner, self.runner = self.runner, None
        if runner is not None:
            await runner.cleanup()
        if self.session is not None:
            await self.session.close()
            self.session = None

    async def pass_on(self, request: web.Request) -> web.StreamResponse:
        assert self.session is not None
        if self.visit is not None and (served := served_from(request)) is not None:
            return await self.visit(request, *served)
        left_out = HOP_BY_HOP | {"authorization", "content-length"}
        headers = {k: v for k, v in request.headers.items() if k.lower() not in left_out}
        headers["Authorization"] = f"Bearer {self.login()}"
        try:
            async with self.session.request(
                request.method,
                f"http://hearth{request.rel_url}",
                headers=headers,
                data=request.content if request.can_read_body else None,
                allow_redirects=False,
                skip_auto_headers=("Content-Type", "User-Agent"),
            ) as answer:
                response = web.StreamResponse(
                    status=answer.status,
                    headers={k: v for k, v in answer.headers.items() if k.lower() not in HOP_BY_HOP},
                )
                await response.prepare(request)
                async for chunk in answer.content.iter_chunked(64 * 1024):
                    await response.write(chunk)
                await response.write_eof()
                return response
        except aiohttp.ClientConnectionError:
            log.warning("hearth didn't answer", exc_info=True)
            return web.json_response({"said": "hearth isn't answering just now: try again in a moment"}, status=503)
