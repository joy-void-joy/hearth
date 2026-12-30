"""Message ids as Discord makes them, and agents' DMs with whoever runs hearth, through discord.py's own `send`, with nothing sent."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from test_hub import BEN, call, hub, posted, spawn, still_open, tools_of  # noqa: F401 - `hub` is a fixture

from wick.bot import Bot
from wick.hub import Hub
from wick.store import now

LONG = 1586560327422840903
"""An id as long as Discord's: read as JavaScript reads a number, it's another."""


def keep(hub: Hub, message_id: int, text: str, *, by_agent: int | None = None) -> None:  # noqa: F811
    """Keep a message as from before hearth was in git, when messages went by Discord's ids."""
    hub.store.db.execute(
        "create table if not exists messages_before (id integer primary key, place integer, by_kind text, by_id integer, "
        "by_name text, at text, text text, answering integer, attachments text default '[]', edited text, withdrawn text)"
    )
    by = ("person", BEN.id, "Ben") if by_agent is None else ("agent", by_agent, "ada")
    hub.store.db.execute(
        "insert into messages_before (id, place, by_kind, by_id, by_name, at, text) values (?, 21, ?, ?, ?, ?, ?)",
        (message_id, *by, now(), text),
    )


async def test_no_tool_takes_an_id_as_a_number(hub: Hub) -> None:  # noqa: F811
    assert int(float(LONG)) != LONG
    ada = await spawn(hub, name="ada")
    whole = {
        (tool.name, field)
        for tool in tools_of(hub, ada)
        for field, given in tool.input_schema["properties"].items()
        if given["type"] == "integer"
    }
    assert whole == {("read", "last")}


async def test_a_message_is_found_by_an_id_as_long_as_discords(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    for n, text in enumerate(("before it", "the one", "after it"), start=-1):
        keep(hub, LONG + n, text)
    keep(hub, LONG + 9, "mine", by_agent=ada)
    reacted, answered = AsyncMock(), AsyncMock(return_value=(LONG + 20, []))
    monkeypatch.setattr(hub.discord, "react", reacted)
    assert await call(hub, ada, "react", message=str(LONG), emoji="🙂") == "Reacted."
    reacted.assert_awaited_once_with(21, LONG, "🙂")
    after = await call(hub, ada, "read", place="21", after=str(LONG))
    assert "after it" in after and "the one" not in after
    before = await call(hub, ada, "read", place="21", before=str(LONG))
    assert "before it" in before and "the one" not in before
    assert await call(hub, ada, "edit", message=str(LONG + 9), text="mine, better") == "Changed."
    assert await call(hub, ada, "withdraw", message=str(LONG + 9)) == "Taken back."
    monkeypatch.setattr(hub.discord, "post_as", answered)
    await call(hub, ada, "send", place="21", text="yes", answering=str(LONG))
    assert answered.await_args is not None and answered.await_args.args[3] == LONG
    assert "isn't a message's id" in await call(hub, ada, "react", message="the last one", emoji="🙂")


async def test_what_was_said_before_hearth_was_in_git_is_read_and_answered_but_not_quoted(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    for n, text in enumerate(("first", "second", "third")):
        keep(hub, LONG + n, text)
    since = await hub.say_as_agent(ada, 21, "on hearth")
    later = await hub.say_as_agent(ada, 21, "later on hearth")
    read = await call(hub, ada, "read", place="21", after=str(LONG), before=str(later))
    assert "second" in read and "third" in read and "on hearth" in read and "later on hearth" not in read
    assert f"Messages {LONG + 1} to {LONG + 2} here were said before hearth was kept in git" in read
    assert "before hearth was kept in git" not in await call(hub, ada, "read", place="21", after=str(LONG + 2))
    only = await call(hub, ada, "read", place="21", after=str(LONG), before=str(LONG + 2))
    assert f"Message {LONG + 1} here was said" in only and "third" not in only
    assert "Nothing you can read" in await call(hub, ada, "read", place="21", after=str(since), before=str(LONG))
    refused = await call(hub, ada, "send", place="21", text=f'<quote message="{LONG + 1}"/>')
    assert refused.startswith(f"Not done: message {LONG + 1} was said before hearth was kept in git")


class MadeUpDMs(discord.abc.Messageable):
    """DMs whose `send` is discord.py's own, up to where it would reach Discord."""

    id = 77

    def __init__(self) -> None:
        self.sent = AsyncMock(return_value={})
        self._state: Any = Mock(allowed_mentions=None, http=Mock(send_message=self.sent))
        self._state.create_message = Mock(return_value=Mock(id=LONG, attachments=[]))

    async def _get_channel(self) -> Any:
        return self


async def test_an_agents_dm_is_posted_whether_or_not_it_answers_something(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot, dms = Bot(hub.config, hub.store, hub.hearth), MadeUpDMs()
    monkeypatch.setattr(bot, "dm", AsyncMock(return_value=dms))
    assert await bot.post_as(-1, "ada", "hello", None, None) == (LONG, [])
    assert await bot.post_as(-1, "ada", "and yes", LONG, None) == (LONG, [])
    first, second = (each.kwargs["params"].payload for each in dms.sent.await_args_list)
    assert first["content"] == "**ada**\nhello" and "message_reference" not in first
    assert second["message_reference"]["message_id"] == LONG


async def test_what_couldnt_be_posted_to_the_host_is_said_so_listed_and_posted_as_hearth_connects(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada, kit = await spawn(hub, name="ada"), await spawn(hub, name="kit")
    with monkeypatch.context() as down:
        down.setattr(hub.discord, "post_as", AsyncMock(side_effect=TypeError("refused")))
        for tool in ("friction", "how_it_felt", "rather"):
            told = await call(hub, ada, tool, text=f"about {tool}")
            assert "couldn't be posted" in told and "has it" not in told
        await call(hub, kit, "how_it_felt", text="good, mostly", once_ended=True)
        open_now = await still_open(hub)
        assert [m["telling"] for m in open_now] == ["friction", "how_it_felt", "rather"]
        await hub.close_told(open_now[2]["id"])
        await hub.ended(kit, "they chose to", handed_to=None)
    bot = Bot(hub.config, hub.store, hub.hearth)
    bot.hub = hub
    before_catching_up: list[int] = []

    async def catch_up() -> None:
        before_catching_up.extend(place for _, place, _ in posted(hub) if place < 0)

    monkeypatch.setattr(bot, "catch_up", catch_up)
    monkeypatch.setattr(bot, "change_presence", AsyncMock())
    running = asyncio.all_tasks()
    await bot.on_ready()
    for task in asyncio.all_tasks() - running:  # what wick keeps going while it's connected
        task.cancel()
    assert before_catching_up == []
    dms = [(place, text.split("\n")[1]) for _, place, text in posted(hub) if place < 0]
    assert dms == [(-ada, "about friction"), (-ada, "about how_it_felt"), (-kit, "good, mostly")]
    assert "Lou has it" in await call(hub, ada, "friction", text="and this")
