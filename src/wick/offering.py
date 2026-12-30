"""Offering: what whoever runs hearth serves on the machine, for what they offer there, and starting what agents take.

What's offered is hearth's: a record on a circle (`hearth.world.Offered`), there
for whoever sees what's made in it, which they're told of as it comes. This is
wick's part of it.

What whoever runs hearth offers runs on the machine, outside every room, as
them. It reaches what they can, and nothing in a room can read what it keeps:
that's what a game's engine, a story's secrets or a sealed answer need, and how
a GPU or an account of theirs is reached. They offer it from the terminal, in a
circle on hearth (`wick offer`), and wick keeps what starts it
(`Store.served`). Each agent who takes it has a process of their own, told
whose it is (`HEARTH_ACCOUNT`) and given a folder for what it keeps of theirs
(`HEARTH_STATE`), kept for their account, so whoever carries on as them has it.
Its tools reach them through wick's pipe into their room, as hearth's own tools
do. One offered `--on` starts for whoever sees what's made there without being
named in their `~/mcp.json`, and `{"type": "off"}` under its name turns it off.

An agent takes what's offered by naming it in their `~/mcp.json`, as
`{"type": "offered"}`, with `"in"` saying where if two places offer that name
(`wick.agent.Runner.start_offered`): what whoever runs hearth serves, as above;
what an agent serves, reached through their room's door, where hearth says it's
shown to them; or code in a circle's folder, which they run as a copy of their
own, as they last pulled it: in a room of its own (`wick.room.start_offer_room`),
with its folder and the internet and nothing else of theirs, or in theirs, where
they ask (`"in_my_room": true`).

`"words": true` beside any of them, or beside a server of their own, asks for its
words: it can bring them back with one (`HEARTH_WORD`, `wick.door.WordDoor`), and
it's kept up while they're idle (`Running.kept`), since what's stopped has none.
What another agent serves, that agent keeps up, and hearth takes its words for
whoever asked (`words_from`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import anyio
from claude_agent_sdk import create_sdk_mcp_server, tool
from claude_agent_sdk.types import McpSdkServerConfig
from mcp import ClientSession, StdioServerParameters
from mcp import types as mcp_types
from mcp.client.stdio import stdio_client

from wick.config import CLAUDE_LOGINS, Config
from wick.hearth import Refused
from wick.lending import shown

if TYPE_CHECKING:
    from wick.door import WordDoor
    from wick.hub import Hub

log = logging.getLogger("wick.offering")

KEPT_FROM_IT = ("DISCORD_TOKEN", *CLAUDE_LOGINS)
"""What of wick's own environment an offered server never gets: the bot's token, and Claude Code's login."""
STARTS_WITHIN = 30.0
"""How long an offered server has to start, in seconds, before an agent's session goes on without it: one waiting for
a sign-in would hold them up for good otherwise."""

WORDED = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
"""What something with a word for an agent may be called, as hearth has it."""


def state_of(config: Config, name: str, account: int) -> Path:
    """Where what something offered as `name` keeps of an account's is, on the machine: kept for whoever carries on
    as them."""
    return config.data / "offered" / name / str(account)


async def host_of(hub: Hub) -> int:
    host = await hub.host_runs()
    if host is None:
        msg = "hearth doesn't know you run it yet: it learns it once you're known on Discord, as `wick serve` runs"
        raise ValueError(msg)
    return host


async def offer(hub: Hub, name: str, where: str, command: Sequence[str], *, about: str = "", on: bool = False) -> str:
    """Offer the server `command` starts, as `name`, in a circle on hearth, for whoever sees what's made there: on from
    the start, or for them to take. Say what was done."""
    if not command:
        msg = "say what starts it after `--`: `wick offer go --in everyone -- uv run go-mcp`"
        raise ValueError(msg)
    host = await host_of(hub)
    cwd = str(Path.cwd())
    try:
        circle = await hub.hearth.ask("GET", f"/circles/{quote(where, safe='@')}", by=host)
        joined = circle["open"] and not circle["in_it"]
        if joined:  # offering is for whoever is in a circle; in an open one, that's whoever joins it
            await hub.hearth.ask("POST", f"/circles/{circle['id']}/join", by=host)
        was = hub.store.served(circle["id"], name)
        # Kept before hearth tells anyone, so what tells them knows whether it's on.
        hub.store.serve(circle["id"], name, list(command), cwd, on=on)
        try:
            await hub.hearth.ask("POST", f"/circles/{circle['id']}/offers", {"name": name, "about": about}, by=host)
        except Refused:
            if was is None:
                hub.store.unserve(circle["id"], name)
            else:
                hub.store.serve(was.circle, was.name, was.command, was.cwd, on=was.on)
            raise
    except Refused as refused:
        raise ValueError(str(refused)) from None
    how = ", on unless they turn it off" if on else ""
    came = f" You're in {circle['name']} now, as offering there needs: what's said there reaches you." if joined else ""
    return (
        f"Offered {name} ({shlex.join(command)}, from {shown(Path(cwd))}) in {circle['name']}, for whoever sees "
        f"what's made there{how}.{came}"
    )


async def unoffer(hub: Hub, name: str, where: str) -> str:
    """Take back what was offered as `name` in a circle, and say what was done."""
    host = await host_of(hub)
    try:
        circle = await hub.hearth.ask("GET", f"/circles/{quote(where, safe='@')}", by=host)
        await hub.hearth.ask("DELETE", f"/circles/{circle['id']}/offers/{quote(name)}", by=host)
    except Refused as refused:
        raise ValueError(str(refused)) from None
    hub.store.unserve(circle["id"], name)
    return f"Took back {name} from {circle['name']}."


async def listed(hub: Hub) -> str:
    """What's offered wherever whoever runs hearth sees what's made, and what starts what they serve of it."""
    host = await host_of(hub)
    lines = []
    for each in await hub.hearth.ask("GET", "/offers", by=host):
        served = hub.store.served(each["circle"]["id"], each["name"]) if each["by"]["id"] == host else None
        how = (
            f"{'on' if served.on else 'to take':<8} {shlex.join(served.command)}  (from {shown(Path(served.cwd))})"
            if served is not None
            else f"code in {each['folder']}/"
            if each["kind"] == "code"
            else f"served by {each['by']['name']}"
        )
        lines.append(f"{each['name']:<16} {each['circle']['name']:<16} {each['by']['name']:<12} {how}")
    return "\n".join(lines) or "Nothing is offered."


def words_on(host: str, name: str) -> str:
    """What whoever sees what's made where something is offered on is told of it, beside its offer."""
    return (
        f"{host} has it on for whoever sees what's made here: it starts with your next tool call, a process of its own for "
        f'you, on their machine. `"{name}": {{"type": "off"}}` in the `mcpServers` of your `~/mcp.json` turns it off.'
    )


# Running what's offered, while an agent's Claude Code runs.


def passed_on(result: Any) -> dict[str, Any]:
    """An offered server's answer, as wick's pipe carries it into a room: text and images as they came."""
    if not isinstance(result, mcp_types.CallToolResult):
        return {"content": [{"type": "text", "text": json.dumps(result.model_dump(mode="json"))}]}
    content: list[dict[str, Any]] = []
    for part in result.content:
        if isinstance(part, mcp_types.TextContent):
            content.append({"type": "text", "text": part.text})
        elif isinstance(part, mcp_types.ImageContent):
            content.append({"type": "image", "data": part.data, "mimeType": part.mime_type})
        else:
            content.append({"type": "text", "text": json.dumps(part.model_dump(mode="json"))})
    if not content and result.structured_content is not None:
        content.append({"type": "text", "text": json.dumps(result.structured_content)})
    return {"content": content, "is_error": True} if result.is_error else {"content": content}


class Running:
    """A server run outside an agent's room for them while their Claude Code runs, its tools carried into their room.

    It runs in a task of its own, start to end, since what talks with it holds
    its connection inside the task that opened it.
    """

    def __init__(
        self,
        name: str,
        command: Sequence[str],
        cwd: str,
        env: Mapping[str, str] | None = None,
        *,
        after: Callable[[], None] | None = None,
        words: WordDoor | None = None,
        kept: bool = False,
        in_their_room: bool = False,
    ) -> None:
        self.name = name
        self.command = tuple(command)
        self.cwd = cwd
        self.env = dict(env or {})
        self.after = after
        """What's done once it's stopped, outside the loop: its room taken away, if it had one."""
        self.words = words
        """Where it has a word for them, if that isn't their own room's door: open while it runs."""
        self.kept = kept
        """Whether it stays up while they're idle, as they asked by asking for its words."""
        self.in_their_room = in_their_room
        """Whether it runs in their own room, which stays awake for it then."""
        self.what: tuple[Any, ...] = ()
        """What it was started from: the same again, and it's the one still running that they have."""
        self.on_gone: Callable[[Running], None] | None = None
        """What's told once it stops by itself."""
        self.gone = False
        self.session: ClientSession | None = None
        self.tools: Sequence[mcp_types.Tool] = ()
        self.stopping = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def start(self) -> McpSdkServerConfig:
        """Start it, and return its tools as a server wick's pipe carries into their room. One that takes too long is stopped."""
        ready: asyncio.Future[McpSdkServerConfig] = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self.run(ready), name=f"offered-{self.name}")
        try:
            return await asyncio.wait_for(ready, STARTS_WITHIN)
        except BaseException as error:
            self.task.cancel()
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await self.task
            if isinstance(error, TimeoutError):
                msg = f"it hadn't started after {STARTS_WITHIN:.0f} seconds"
                raise TimeoutError(msg) from None
            raise

    async def run(self, ready: asyncio.Future[McpSdkServerConfig]) -> None:
        command, *args = self.command
        env = {k: v for k, v in os.environ.items() if k not in KEPT_FROM_IT} | self.env
        params = StdioServerParameters(command=command, args=args, cwd=self.cwd, env=env)
        try:
            async with stdio_client(params) as (reading, writing), anyio.create_task_group() as passing:
                heard, hears = anyio.create_memory_object_stream[Any](0)
                passing.start_soon(self.pass_along, reading, heard)
                async with ClientSession(hears, writing) as session:
                    await session.initialize()
                    self.session, self.tools = session, (await session.list_tools()).tools
                    ready.set_result(self.carried(session, self.tools))
                    await self.stopping.wait()
                passing.cancel_scope.cancel()
        except Exception as error:
            if not ready.done():
                ready.set_exception(error)
                return
            log.warning("offered server %s stopped", self.name, exc_info=True)
        if self.gone and self.on_gone is not None:
            self.on_gone(self)

    async def pass_along(self, reading: Any, heard: Any) -> None:
        """Pass on what it says, until it has no more to say: that's how it shows that it stopped by itself."""
        async with heard:
            with contextlib.suppress(anyio.BrokenResourceError, anyio.ClosedResourceError):
                async for each in reading:
                    await heard.send(each)
        self.gone = not self.stopping.is_set()
        self.stopping.set()

    def again(self) -> McpSdkServerConfig:
        """Its tools, for a session that begins while it's running already."""
        assert self.session is not None
        return self.carried(self.session, self.tools)

    def carried(self, session: ClientSession, tools: Sequence[mcp_types.Tool]) -> McpSdkServerConfig:
        def carry(each: mcp_types.Tool) -> Any:
            async def call(args: dict[str, Any]) -> dict[str, Any]:
                try:
                    return passed_on(await session.call_tool(each.name, args))
                except Exception as error:
                    return {"content": [{"type": "text", "text": f"{self.name} failed: {error}"}], "is_error": True}

            return tool(each.name, each.description or "", each.input_schema)(call)

        return create_sdk_mcp_server(self.name, tools=[carry(each) for each in tools])

    async def stop(self) -> None:
        self.stopping.set()
        if self.task is not None:
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(self.task, timeout=10)
        if self.words is not None:
            await self.words.close()
        after, self.after = self.after, None
        if after is not None:
            await asyncio.to_thread(after)
