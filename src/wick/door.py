"""An agent's door to hearth: a socket only their room sees, which passes their calls on with their login.

In the room it's `http://localhost:5810`, for git, curl, or anything else, and
needs no login: whatever comes through is theirs, and the login wick has for them
stays on the machine, where no room reads it. (They can make themselves another
there, as anyone can for their own account.) A login given with a call is left out, so
nobody else's opens anything from here, whoever runs hearth's included.

What another agent serves comes through it too, at the address they chose, where
hearth says it's shown to them: `http://<address>.localhost:5810`, or
`/served/<address>/` (`wick.web.served_from`).

A server an agent takes that runs outside their room has a narrower one, where they
ask for its words (`"words": true`): it takes a word for them, as from that server,
and nothing else of hearth's opens through it (`WordDoor`).

Where rooms have the GPU, a socket beside it, `gpu.sock`, is where `gpu` in their
room asks wick whose turn on the card it is, and says what a job of theirs is for
(`wick.gpu`): it isn't hearth's, so it doesn't pass through to hearth.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import socket
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiohttp
from aiohttp import web

from wick import gpu
from wick.hearth import Refused
from wick.web import HOP_BY_HOP, served_from

type Visit = Callable[[web.Request, str, str], Awaitable[web.StreamResponse]]
"""Reaching what another agent serves, by the address it's at, and the path asked of it."""
type Answer = Callable[[web.Request], Awaitable[web.StreamResponse]]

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
    def __init__(
        self,
        hearth: Path,
        folder: Path,
        login: Callable[[], str],
        visit: Visit | None = None,
        card: Answer | None = None,
    ) -> None:
        self.hearth = hearth
        self.folder = folder
        self.login = login
        """Their login as it is now: it changes as they carry on as someone."""
        self.visit = visit
        self.card = card
        """What answers `gpu` in their room, where rooms have the GPU."""
        self.runner: web.AppRunner | None = None
        self.card_runner: web.AppRunner | None = None
        self.session: aiohttp.ClientSession | None = None

    @property
    def is_open(self) -> bool:
        return self.runner is not None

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
        if self.card is not None:
            card = web.Application(client_max_size=64 * 1024)
            card.router.add_route("*", "/{tail:.*}", self.card)
            self.card_runner = web.AppRunner(card, access_log=None)
            await self.card_runner.setup()
            await web.SockSite(self.card_runner, listening(self.folder, gpu.SOCKET)).start()

    async def close(self) -> None:
        runner, self.runner = self.runner, None
        if runner is not None:
            await runner.cleanup()
        card, self.card_runner = self.card_runner, None
        if card is not None:
            await card.cleanup()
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


class WordDoor:
    """Where one server an agent took has a word for them: `POST` with `{"text": "..."}`. It's told to them as from that
    server, whatever it calls itself, and nothing else opens here."""

    def __init__(self, give: Callable[[str], Awaitable[None]], folder: Path | None = None) -> None:
        self.give = give
        self.folder = folder
        """Where its socket is, for a server in a room, which reaches it at a port of the room's own. Without one, it's
        on the machine's loopback, under a path nobody else is told."""
        self.runner: web.AppRunner | None = None

    async def open(self) -> str:
        """Open it, and return its address on the machine: in a room, it's `wick.room.WORD_AT`."""
        app = web.Application(client_max_size=64 * 1024)
        path = "/me/word" if self.folder is not None else f"/{secrets.token_urlsafe(24)}/me/word"
        app.router.add_post(path, self.take)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        if self.folder is not None:
            self.folder.mkdir(parents=True, exist_ok=True)
            await web.SockSite(self.runner, listening(self.folder, SOCKET)).start()
            return path
        await web.TCPSite(self.runner, "127.0.0.1", 0).start()
        return f"http://127.0.0.1:{self.runner.addresses[0][1]}{path}"

    async def close(self) -> None:
        runner, self.runner = self.runner, None
        if runner is not None:
            await runner.cleanup()
            if self.folder is not None:
                with contextlib.suppress(OSError):
                    (self.folder / SOCKET).unlink(missing_ok=True)
                    self.folder.rmdir()

    async def take(self, request: web.Request) -> web.Response:
        try:
            given = json.loads(await request.read())
        except ValueError:
            given = None
        text = given.get("text") if isinstance(given, dict) else None
        if not isinstance(text, str):
            return web.json_response({"said": 'a word is JSON: `{"text": "your turn"}`'}, status=422)
        try:
            await self.give(text)
        except Refused as refused:
            return web.json_response({"said": str(refused)}, status=refused.status)
        except aiohttp.ClientError, OSError, RuntimeError:
            log.warning("hearth didn't take a word", exc_info=True)
            return web.json_response({"said": "hearth isn't answering just now: try again in a moment"}, status=503)
        return web.json_response({"said": "told"})
