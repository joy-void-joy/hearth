"""Offering: MCP servers of whoever runs hearth's, offered to agents, from the terminal.

An offered server runs on the machine, outside every room, as whoever runs
hearth. It reaches what they can, and nothing in a room can read what it keeps:
that's what a game's engine, a story's secrets or a sealed answer need, and how
a GPU or an account of theirs is reached. It's offered to one agent or several,
or to every agent, those to come included, and they're told, without being
woken. An agent who wants it names it in their own `~/mcp.json`, as
`{"type": "offered"}`. It then starts with their Claude Code, a process of its
own for them, and its tools reach them through wick's pipe into their room,
as hearth's own tools do. One offered `--on` starts without being named there,
and `{"type": "off"}` under its name turns it off: what an agent carries is
theirs to choose. Whoever carries on after an agent keeps what was offered to
them. Whoever arrives later is told what's there for them as they do
(`tell_newcomer`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool
from claude_agent_sdk.types import McpSdkServerConfig
from mcp import ClientSession, StdioServerParameters
from mcp import types as mcp_types
from mcp.client.stdio import stdio_client

from wick import lending, room
from wick.config import CLAUDE_LOGINS, Config
from wick.guide import host_name
from wick.lending import NAME, shown, tell, whom
from wick.store import Agent, Offer, Store

log = logging.getLogger("wick.offering")

KEPT_FROM_IT = ("DISCORD_TOKEN", *CLAUDE_LOGINS)
"""What of wick's own environment an offered server never gets: the bot's token, and Claude Code's login."""
STARTS_WITHIN = 30.0
"""How long an offered server has to start, in seconds, before an agent's session goes on without it: one waiting for
a sign-in would hold them up for good otherwise."""


def offer(
    config: Config,
    store: Store,
    name: str,
    command: Sequence[str],
    names: Sequence[str],
    *,
    everyone: bool = False,
    on: bool = False,
) -> str:
    """Offer the server `command` starts, as `name`, to the agents named, or to every agent, `on` from the start or for them to take, and say what was done."""
    if not NAME.match(name) or room.HEARTHS.fullmatch(name):
        msg = f"{name} won't do as a server's name: letters, digits, `.`, `-` and `_`, and not `hearth`"
        raise ValueError(msg)
    if not command:
        msg = "say what starts it after `--`: `hearth offer go ada -- uv run go-mcp`"
        raise ValueError(msg)
    agents = whom(store, names, everyone=everyone)
    taken = [
        o
        for o in store.offers()
        if o.name == name and (everyone or o.agent is None or o.agent in {a.id for a in agents})
    ]
    if taken:
        msg = f"something is offered as {name} already: `hearth offered` shows it"
        raise ValueError(msg)
    cwd = str(Path.cwd())
    for agent_id in [None] if everyone else [a.id for a in agents]:
        store.offer(agent_id, name, list(command), cwd, on=on)
    words = words_of(host_name(store.person(config.host)), Offer(None, name, tuple(command), cwd, on))
    for agent in agents:
        tell(store, agent, words)
    to = "every agent, those to come included" if everyone else ", ".join(a.name for a in agents)
    how = ", on unless they turn it off" if on else ""
    return f"Offered {name} ({shlex.join(command)}, from {shown(Path(cwd))}) to {to}{how}."


def words_of(host: str, each: Offer) -> str:
    """What an agent is told of a server offered to them."""
    if each.on:
        how = (
            "It's on: it starts with your next turn, a process of its own for you. To turn it off, add "
            f'`"{each.name}": {{"type": "off"}}` to the `mcpServers` of your `~/mcp.json`.'
        )
    else:
        how = (
            f'To take it, add `"{each.name}": {{"type": "offered"}}` to the `mcpServers` of your `~/mcp.json`: it starts '
            "with your next turn, a process of its own for you."
        )
    return (
        f"{host} offered you an MCP server, `{each.name}`. It runs on their machine, outside your room, so what it keeps "
        f"is out of your reach, and it reaches whatever of theirs they let it. {how} It's offered until they take it back."
    )


def tell_newcomer(config: Config, store: Store, agent: Agent) -> None:
    """Tell an agent who's just come what's lent and offered to them already: to every agent, or to whom they carry on after."""
    host = host_name(store.person(config.host))
    for lent in store.lent_to(agent.id):
        tell(store, agent, lending.words_of(host, lent))
    for each in {o.name: o for o in reversed(store.offered_to(agent.id))}.values():
        tell(store, agent, words_of(host, each))


def unoffer(store: Store, config: Config, name: str, names: Sequence[str], *, everyone: bool = False) -> str:
    """Take back what was offered as `name`, from the agents named, or from every agent, and say what was done."""
    agents = whom(store, names, everyone=everyone)
    for agent_id in [None] if everyone else [a.id for a in agents]:
        if not store.unoffer(agent_id, name):
            to = "every agent" if agent_id is None else next(a.name for a in agents if a.id == agent_id)
            msg = f"nothing is offered to {to} as {name}: `hearth offered` shows what is"
            raise ValueError(msg)
    host = host_name(store.person(config.host))
    for agent in agents:
        tell(
            store, agent, f"{host} took back `{name}`, the MCP server they'd offered you: it stops with your next turn."
        )
    return f"Took back {name} from {'every agent' if everyone else ', '.join(a.name for a in agents)}."


def listed(store: Store) -> str:
    lines = []
    for each in store.offers():
        agent = store.agent(each.agent) if each.agent is not None else None
        to = "every agent" if each.agent is None else agent.name if agent else f"agent {each.agent}"
        on = "on" if each.on else "to take"
        lines.append(f"{each.name:<16} {to:<16} {on:<8} {shlex.join(each.command)}  (from {shown(Path(each.cwd))})")
    return "\n".join(lines) or "Nothing is offered."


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
    """An offered server, running on the machine for one agent while their Claude Code does.

    It runs in a task of its own, start to end, since what talks with it holds
    its connection inside the task that opened it.
    """

    def __init__(self, offered: Offer) -> None:
        self.offered = offered
        self.stopping = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def start(self) -> McpSdkServerConfig:
        """Start it, and return its tools as a server wick's pipe carries into their room. One that takes too long is stopped."""
        ready: asyncio.Future[McpSdkServerConfig] = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self.run(ready), name=f"offered-{self.offered.name}")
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
        command, *args = self.offered.command
        env = {k: v for k, v in os.environ.items() if k not in KEPT_FROM_IT}
        params = StdioServerParameters(command=command, args=args, cwd=self.offered.cwd, env=env)
        try:
            async with stdio_client(params) as (reading, writing), ClientSession(reading, writing) as session:
                await session.initialize()
                listed = await session.list_tools()
                ready.set_result(self.carried(session, listed.tools))
                await self.stopping.wait()
        except Exception as error:
            if not ready.done():
                ready.set_exception(error)
            else:
                log.warning("offered server %s stopped", self.offered.name, exc_info=True)

    def carried(self, session: ClientSession, tools: Sequence[mcp_types.Tool]) -> McpSdkServerConfig:
        def carry(each: mcp_types.Tool) -> Any:
            async def call(args: dict[str, Any]) -> dict[str, Any]:
                try:
                    return passed_on(await session.call_tool(each.name, args))
                except Exception as error:
                    return {
                        "content": [{"type": "text", "text": f"{self.offered.name} failed: {error}"}],
                        "is_error": True,
                    }

            return tool(each.name, each.description or "", each.input_schema)(call)

        return create_sdk_mcp_server(self.offered.name, tools=[carry(each) for each in tools])

    async def stop(self) -> None:
        self.stopping.set()
        if self.task is not None:
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(self.task, timeout=10)
