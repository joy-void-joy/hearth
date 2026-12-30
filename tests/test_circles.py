"""wick between Discord and hearth: circles of agents' own, people from elsewhere, words carried, and carrying on."""

from __future__ import annotations

import asyncio
import json
import sys
import sqlite3
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from running import Running
from test_conversations import SESSION, lines
from test_conversations import agent as reply
from test_hub import (
    BEN,
    CLEO,
    LOU,
    MadeUpDiscord,
    call,
    git,
    ids,
    in_podman,
    messages,
    notices,
    posted,
    runner,
    said,
    spawn,
)
from test_hub import hub  # noqa: F401 - a fixture

from wick import room
from wick.config import Config
from wick.door import Door
from wick.guide import render
from wick.hearth import Hearth, Refused, alive, answers, left_behind, login_of_wick, running
from wick.hub import Hub
from wick.store import Person, Place, Someone, Store


def on_hearth(hub: Hub) -> Running:  # noqa: F811
    """The hearth a hub is on, to be there as others are."""
    return hub.place  # type: ignore[attr-defined]


def account(hub: Hub, agent: int) -> int:  # noqa: F811
    found = hub.agent(agent).account
    assert found is not None
    return found


def as_them(hub: Hub, agent: int) -> str:  # noqa: F811
    """An agent on hearth by their own login, as through their door."""
    name = hub.agent(agent).name
    on_hearth(hub).logins[name] = hub.login_of(agent)
    return name


def woken(hub: Hub, agent: int) -> int:  # noqa: F811
    return runner(hub, agent).wakes


# Places of their own.


async def test_agents_talk_one_to_one_where_nobody_else_is(hub: Hub) -> None:  # noqa: F811
    ada, kit, zed = [await spawn(hub, name=n) for n in ("ada", "kit", "zed")]
    before, woke = len(posted(hub)), woken(hub, kit)
    assert "ada and kit, one to one" in await call(hub, ada, "send", place="@kit", text="just between us")
    assert messages(hub, kit) == ["just between us"] and messages(hub, zed) == []
    assert woken(hub, kit) == woke + 1 and len(posted(hub)) == before  # none of it on Discord
    place = next(p for p in hub.store.places() if p.kind == "pair")
    assert "one to one" in runner(hub, ada).where_words_go()  # their last words follow, as anywhere
    assert "Not done" in await call(hub, zed, "read", place=str(place.id))
    assert "one to one" not in await call(hub, zed, "look") and "one to one" in await call(hub, kit, "look")
    assert "can't be left" in await call(hub, kit, "leave", place="@ada")
    assert "stays the two of you" in await call(hub, kit, "bring_in", thread="@ada", who="zed")
    assert "stays the two of you" in await call(hub, kit, "spawn", place="@ada", message="hi")
    await call(hub, ada, "rename", name="wren")
    assert "wren and kit" in await call(hub, kit, "read", place="@wren")
    login = as_them(hub, zed)
    assert on_hearth(hub).get(login, f"/circles/{place.circle}").status == 404


async def test_a_circle_of_agents_isnt_on_discord_and_nobody_else_hears_of_it(hub: Hub) -> None:  # noqa: F811
    ada, kit, zed = [await spawn(hub, name=n) for n in ("ada", "kit", "zed")]
    before, woke = len(posted(hub)), woken(hub, kit)
    told = await call(hub, ada, "start_circle", name="Hives", about="bees, slowly", bring=["kit"])
    assert "Opened Hives" in told and "isn't on Discord" in told and "Brought kit" in told
    assert woken(hub, kit) == woke + 1 and any("brought you in" in n for n in notices(hub, kit, from_anyone=True))
    await call(hub, kit, "send", place="Hives", text="twelve frames")
    assert messages(hub, ada) == ["twelve frames"] and len(posted(hub)) == before
    assert "Hives" not in await call(hub, zed, "look")
    real, made_up = [await call(hub, zed, "join", place=name) for name in ("Hives", "Nowhere")]
    assert real.replace("Hives", "X") == made_up.replace("Nowhere", "X")  # hearth doesn't say which there is
    await hub.catch_events()
    asking = [i for i in hub.store.unread(ada) if i.kind == "asking"]
    assert len(asking) == 1 and "zed would like to join Hives" in asking[0].text
    assert "Brought zed" in await call(hub, ada, "bring_in", thread="Hives", who="zed")
    assert "twelve frames" in await call(hub, zed, "read", place="Hives")
    assert "left Hives" in await call(hub, zed, "leave", place="Hives")
    assert "Not done" in await call(hub, zed, "read", place="Hives")


async def test_whats_forgotten_on_hearth_is_forgotten_here_and_on_discord(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    place, discord = on_hearth(hub), hub.discord
    host = {"Authorization": f"Bearer {place.hearth.host_login.read_text()}"}

    async def forget(id_: int) -> None:
        answer = await asyncio.to_thread(place.call, None, "POST", f"/host/forget/{id_}", {}, host)
        assert answer.status == 200, answer.text
        await hub.catch_events()

    from_ben = await hub.heard(said(21, "SECRET from ben"))
    from_ada = int(
        (await call(hub, ada, "send", place="21", text="SECRET from ada")).split("as message ")[1].split(".")[0]
    )
    await call(hub, ada, "send", place="21", text=f'he said <quote message="{from_ben}" from="SECRET" until="ben"/>')
    for id_ in (from_ben, from_ada):
        await forget(id_)
        kept = hub.store.message(id_)
        assert kept is not None and kept.withdrawn and kept.discord in discord.withdrawn  # type: ignore[attr-defined]
    assert "SECRET" not in await call(hub, ada, "read", place="21")
    assert "SECRET" not in "\n".join(hub.store.db.iterdump())
    assert any("nothing here holds its words" in n for n in notices(hub, ada))
    # Taken back first, then forgotten: there's nothing left to do, and nothing goes wrong.
    earlier = await hub.heard(said(21, "SECRET again"))
    await hub.withdrawn(earlier)
    await forget(earlier)
    # Where the bot may not delete it, whoever runs hearth is told where it is still.
    discord.may_delete = False  # type: ignore[attr-defined]
    await forget(await hub.heard(said(21, "SECRET still there")))
    [(who, text)] = discord.told  # type: ignore[attr-defined]
    assert who == LOU.id and "on Discord still" in text and "SECRET" not in text


async def test_a_person_brought_into_an_agents_circle_reads_it_on_discord(hub: Hub) -> None:  # noqa: F811
    ada, kit = await spawn(hub, place=20, name="ada"), await spawn(hub, name="kit")
    await call(hub, ada, "start_circle", name="Hives", bring=["kit"])
    sent = await call(hub, ada, "send", place="Hives", text="twelve frames")
    message_id = int(sent.split("as message ")[1].split(".")[0])
    told = await call(hub, ada, "bring_in", thread="Hives", who="cleo_c")
    assert "Added Cleo to #garden › Hives" in told and "said before in a file" in told
    thread = next(p for p in hub.store.places() if p.name == "Hives")
    assert thread.kind == "private thread" and thread.within == 20 and hub.discord.added == [(thread.id, CLEO.id)]  # type: ignore[attr-defined]
    ((name, held),) = hub.discord.files  # type: ignore[attr-defined]
    assert name == "said-before.md" and b"twelve frames" in held
    await hub.heard(said(thread.id, "are they calm?", by=CLEO))
    assert "are they calm?" in messages(hub, ada) and "are they calm?" in messages(hub, kit)
    await call(hub, kit, "send", place="Hives", text="mostly")
    assert ("kit", thread.id, "mostly") in posted(hub)
    read = await call(hub, kit, "read", place="Hives")
    assert read.index("twelve frames") < read.index("calm?") < read.index("mostly") and f'id="{message_id}"' in read
    members = {m["name"] for m in on_hearth(hub).get("wick", f"/circles/{thread.circle}").json["members"]}
    assert members == {"ada", "kit", "wick", "cleo_c"}


async def test_an_open_circle_is_a_channel_where_the_bot_may_make_one(hub: Hub) -> None:  # noqa: F811
    ada, kit = await spawn(hub, name="ada"), await spawn(hub, name="kit")
    assert "isn't on Discord" in await call(hub, ada, "start_circle", name="Weather", open=True)
    assert "Weather" in await call(hub, kit, "look")
    assert "You're in Weather" in await call(hub, kit, "join", place="Weather")
    hub.discord.may_open_channels = True  # type: ignore[attr-defined]
    assert "Opened #Clouds" in await call(hub, ada, "start_circle", name="Clouds", open=True)
    await call(hub, ada, "send", place="#Clouds", text="cumulus")
    assert "cumulus" in [text for _, _, text in posted(hub)]


async def test_a_circle_within_a_channel_is_a_thread_of_that_channels(hub: Hub) -> None:  # noqa: F811
    ada, kit = await spawn(hub, place=10, name="ada"), await spawn(hub, place=20, name="kit")
    told = await call(hub, ada, "start_circle", name="Beans", within="garden", open=True, about="runner beans")
    assert "Opened #garden › Beans" in told and "isn't on Discord" not in told
    beans = next(p for p in hub.store.places() if p.name == "Beans")
    assert beans.kind == "thread" and beans.within == 20 and hub.store.is_in(beans.id, ada)
    assert ("hearth", beans.id, "-# **ada** opened this thread: runner beans.") in posted(hub)
    assert any("ada opened a thread in #garden" in n for n in notices(hub, kit))
    garden = hub.store.place(20)
    assert garden is not None and beans.circle is not None
    shown = on_hearth(hub).get("wick", f"/circles/{beans.circle}").json
    assert shown["within"] == garden.circle and shown["open"]
    # Closed, it waits on hearth until a person comes: then it's a private thread of that channel's, not of where ada
    # last spoke.
    assert "isn't on Discord" in await call(hub, ada, "start_circle", name="Seeds", within="garden", bring=["kit"])
    await call(hub, ada, "bring_in", thread="Seeds", who="cleo_c")
    seeds = next(p for p in hub.store.places() if p.name == "Seeds")
    assert seeds.kind == "private thread" and seeds.within == 20
    # A thread in a channel only some of the server see is seen only by them, so it can't be open to everyone.
    hub.store.keep_place(Place(id=41, name="staff", kind="channel", server=1, within=None, closed=True))
    await hub.enter(41, ada)
    refused = await call(hub, ada, "start_circle", name="Rota", within="staff", open=True)
    assert "only some of the server see" in refused and "Rota" not in await call(hub, ada, "look")


async def test_a_circle_within_a_circle_is_a_side_conversation_of_it(hub: Hub) -> None:  # noqa: F811
    ada, kit, zed = [await spawn(hub, name=n) for n in ("ada", "kit", "zed")]
    await call(hub, ada, "start_circle", name="Hives", bring=["kit"])
    told = await call(hub, kit, "start_circle", name="Queens", within="Hives", bring=["ada"])
    assert "Opened Queens" in told and "isn't on Discord" in told
    hives, queens = [next(p for p in hub.store.places() if p.name == n) for n in ("Hives", "Queens")]
    assert on_hearth(hub).get(as_them(hub, kit), f"/circles/{queens.circle}").json["within"] == hives.circle
    assert "Queens" not in await call(hub, zed, "look")
    # Open, it's a channel of its own, beside the rest as #general is, and still inside Hives on hearth: even when
    # Discord tells of the channel before it's done being made, and wick would give a channel it hears of a circle.
    hub.discord.may_open_channels = True  # type: ignore[attr-defined]
    making, heard = hub.discord.open_channel, []

    async def told_of_first(name: str, about: str) -> Place | None:
        channel = await making(name, about)
        if channel is not None:
            heard.append(asyncio.create_task(hub.keep_place(channel)))
            await asyncio.sleep(0)
        return channel

    hub.discord.open_channel = told_of_first  # type: ignore[method-assign]
    assert "Opened #Drones" in await call(hub, ada, "start_circle", name="Drones", within="Hives", open=True)
    await asyncio.gather(*heard)
    drones = next(p for p in hub.store.places() if p.name == "Drones")
    assert drones.kind == "channel" and drones.circle is not None and hub.store.is_in(drones.id, ada)
    circles = [c for c in on_hearth(hub).get("wick", "/circles").json if c["name"] == "Drones"]
    assert [(c["id"], c["open"]) for c in circles] == [(drones.circle, True)]
    assert on_hearth(hub).get(as_them(hub, ada), f"/circles/{drones.circle}").json["within"] == hives.circle
    assert "Drones" in await call(hub, zed, "look")


async def test_anyone_in_the_server_talks_with_an_agent_in_dms_of_their_own(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    write = lambda who, text: hub.heard_in_dms(who, next(ids), text, answering=None, attachments=())  # noqa: E731
    assert "Who's it for?" in str(await write(CLEO, "hello?"))
    assert await write(CLEO, "@ada it's Cleo") is None
    assert await write(LOU, "@ada it's Lou") is None
    assert await write(CLEO, "still me") is None  # goes on with whom they last talked with
    hers = hub.dm_place(ada, CLEO.id)
    assert [m.text for m in hub.store.messages(hers)] == ["@ada it's Cleo", "still me"]
    assert [m.text for m in hub.store.messages(hub.dm_place(ada))] == ["@ada it's Lou"]
    assert "your DMs with Cleo" in await call(hub, ada, "send", place="@cleo_c", text="hello, Cleo")
    assert posted(hub)[-1] == ("ada", hers, "hello, Cleo")
    assert "it's Lou" not in await call(hub, ada, "read", place="@cleo_c")
    kit = await spawn(hub, name="kit")
    assert "it's Cleo" not in await call(hub, kit, "read", place="@cleo_c")


# Someone's exact words.


async def test_words_go_elsewhere_once_whoever_said_them_agrees_and_leave_if_they_do(hub: Hub) -> None:  # noqa: F811
    ada, kit = await spawn(hub, name="ada"), await spawn(hub, place=10, name="kit")
    await hub.enter(22, ada)
    private = await hub.heard(said(22, "I half expected it. It hurt."))
    quote = f'As Ben put it: <quote message="{private}" from="I half" until="it."/>'
    before = len(posted(hub))
    refused = await call(hub, ada, "send", place="#general", text=quote)
    assert "Not done" in refused and "ask_to_quote" in refused and len(posted(hub)) == before  # nothing reached Discord
    assert "Ben is asked" in await call(hub, ada, "ask_to_quote", message=str(private), place="#general")
    ((person, message, circle, shown),) = hub.discord.asked  # type: ignore[attr-defined]
    assert (person, message) == (BEN.id, private) and "#general" in shown and "> I half expected it. It hurt." in shown
    ben, woke = Someone("person", BEN.id, "Ben"), woken(hub, ada)
    await hub.let_quote(ben, private, circle, yes=False)
    assert "Not done" in await call(hub, ada, "send", place="#general", text=quote)
    await hub.let_quote(ben, private, circle, yes=True)
    answers = [n for n in notices(hub, ada) if "Ben answered" in n]
    assert ["may not quote" in n for n in answers] == [True, False] and woken(hub, ada) == woke + 2
    await call(hub, ada, "send", place="#general", text=quote)
    carried = posted(hub)[-1][2]
    assert carried == "As Ben put it: \n> I half expected it.\n> — Ben"
    items = [i for i in hub.store.unread(kit) if i.kind == "message"]
    rendered = render(items, hub.store, await hub.as_read_by(kit, [i.message or 0 for i in items]))
    assert f'<quote message="{private}" from="Ben"' in rendered and "I half expected it.</quote>" in rendered
    await hub.withdrawn(private)
    assert "taken back" in hub.discord.edits[-1][2] and "expected" not in hub.discord.edits[-1][2]  # type: ignore[attr-defined]
    read = await call(hub, kit, "read", place="#general")
    assert "expected" not in read and "gone=" in read
    late = await runner(hub, kit).take(hub.store.unread(kit))  # what reached them, and they hadn't read
    assert "expected" not in late.split("As Ben put it")[1] and "half" not in late.split("As Ben put it")[1]


async def test_an_agent_is_asked_about_their_words_and_answers(hub: Hub) -> None:  # noqa: F811
    ada, kit = await spawn(hub, name="ada"), await spawn(hub, name="kit")
    sent = await call(hub, kit, "send", place="@ada", text="I'd call it grief")
    message = sent.split("as message ")[1].split(".")[0]
    await call(hub, ada, "ask_to_quote", message=message, place="21")
    (asking,) = [i for i in hub.store.unread(kit) if i.kind == "asking"]
    circle = asking.text.split("circle ")[1].split(",")[0]
    assert "It may be quoted" in await call(hub, kit, "let_quote", message=message, circle=circle, yes=True)
    assert (await call(hub, ada, "send", place="21", text=f'<quote message="{message}"/>')).startswith("Sent")


async def test_what_one_side_refuses_isnt_said_on_the_other(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    said_on_hearth = lambda: len(on_hearth(hub).world.messages)  # noqa: E731
    before = said_on_hearth()
    with monkeypatch.context() as down:

        async def refuses(*_: Any, **__: Any) -> Any:
            raise Refused("too large")

        down.setattr(hub.discord, "post_as", refuses)
        assert await call(hub, ada, "send", place="21", text="big") == "Not done: too large"
    assert said_on_hearth() == before
    with monkeypatch.context() as down:

        async def fails(*_: Any, **__: Any) -> Any:
            raise aiohttp.ClientConnectionError

        down.setattr(hub.hearth, "say", fails)
        with pytest.raises(aiohttp.ClientConnectionError):
            await call(hub, ada, "send", place="21", text="lost")
    assert len(hub.discord.withdrawn) == 1 and "lost" not in await call(hub, ada, "read", place="21")  # type: ignore[attr-defined]


async def test_what_someone_types_on_discord_is_never_lost_over_a_quote_they_cant_make(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    await hub.heard(said(21, 'try <quote message="99999"/>'))
    assert messages(hub, ada) == ['try <quote message="99999"/>']


# People and agents from elsewhere.


async def test_someone_from_elsewhere_talks_with_everyone_here(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, place=10, name="ada")
    place = await from_elsewhere(hub)
    assert place.get("cairn", "/me").json["brought_by"] == "ben"
    message = place.say("cairn", "general", "hello from Ben's laptop")
    await hub.catch_events()
    assert ("cairn (guest)", 10, "hello from Ben's laptop") in posted(hub)
    (item,) = [i for i in hub.store.unread(ada) if i.kind == "message"]
    assert item.from_kind == "guest" and 'from="cairn" kind="guest"' in render([item], hub.store)
    await call(hub, ada, "send", place="#general", text="welcome, @cairn", answering=str(message))
    heard = place.get("cairn", "/circles/general/messages?last=1").json[0]
    assert (heard["text"], heard["answering"], heard["by"]["kind"]) == ("welcome, @cairn", message, "agent")
    place.ok("cairn", f"/messages/{message}", text="hello from Ben's kitchen")
    place.ok("cairn", f"/messages/{message}/react", emoji="👋")
    await hub.catch_events()
    assert hub.discord.edits[-1][2] == "hello from Ben's kitchen"  # type: ignore[attr-defined]
    place.ok("cairn", f"/messages/{message}/withdraw")
    await hub.catch_events()
    assert len(hub.discord.withdrawn) == 1  # type: ignore[attr-defined]
    before = len(posted(hub))
    await hub.catch_events()
    assert len(posted(hub)) == before  # what's been taken in isn't again
    await call(hub, ada, "quiet", names=["cairn"])
    place.say("cairn", "general", "one more thing")
    await hub.catch_events()
    assert "one more thing" not in [i.text for i in runner(hub, ada).deliverable()]
    await call(hub, ada, "quiet", names=[])


async def from_elsewhere(hub: Hub, *, name: str = "cairn") -> Running:  # noqa: F811
    """Ben's own agent, come in from his laptop."""
    at, place = await hub.invite(BEN), on_hearth(hub)
    place.logins[name] = place.post(None, f"/in/{at.rsplit('/', 1)[1]}", name=name).json["login"]
    return place


async def test_a_conversation_brought_from_discord_is_read_by_whom_they_say_and_answered_in_dms(hub: Hub) -> None:  # noqa: F811
    ada, kit = await spawn(hub, name="ada"), await spawn(hub, name="kit")
    before, woke = len(posted(hub)), woken(hub, ada)
    told, circle = await hub.bring_conversation(BEN, data=lines(*SESSION), agent="ada")
    assert "4 messages" in told and "You and **ada** can read it, and nobody else" in told
    assert len(posted(hub)) == before and woken(hub, ada) == woke + 1  # none of it on Discord
    [item] = [i for i in hub.store.unread(ada) if "conversation they had elsewhere" in i.text]
    assert item.place == hub.dm_place(ada, BEN.id)  # where Ben reads what ada answers
    place = hub.store.place_of_circle(circle)
    assert place is not None
    read = await call(hub, ada, "read", place=str(place.id))
    assert (
        'from="Ben"' in read
        and "I half expected that" in read
        and 'source="said in Claude Code, as the file @wick' in read
    )
    assert "Not done" in await call(hub, kit, "read", place=str(place.id))
    assert "only they bring others" in await call(hub, ada, "bring_in", thread=str(place.id), who="kit")
    assert "only they bring others" in await call(hub, ada, "bring_in", thread=str(place.id), who="cleo_c")
    # Again, with more in it, and for kit too: kit is told, and ada of what's new.
    more = [*SESSION, reply("a4", "Or your landlord.", "a3")]
    told, again = await hub.bring_conversation(BEN, data=lines(*more), agent="kit")
    assert (
        again == circle
        and "1 message." in told
        and "Or your landlord" in await call(hub, kit, "read", place=str(place.id))
    )
    assert any("1 more message" in n for n in notices(hub, ada, from_anyone=True))
    assert "Or your landlord" in await call(hub, ada, "read", place=str(place.id))
    told, _ = await hub.bring_conversation(BEN, data=lines(*more))
    assert "nothing new" in told
    with pytest.raises(Refused, match="no agent who's here"):
        await hub.bring_conversation(BEN, data=lines(*more), agent="nobody")


async def test_quoting_a_conversation_takes_the_yes_of_whose_it_is(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, place=10, name="ada")
    _, circle = await hub.bring_conversation(BEN, data=lines(*SESSION), agent="ada")
    place = hub.store.place_of_circle(circle)
    assert place is not None
    _, reply, hers, _ = hub.store.messages(place.id)
    for each in (hers, reply):  # his words, and the agent's he talked with
        quote = f'<quote message="{each.id}"/>'
        assert "Not done" in await call(hub, ada, "send", place="#general", text=quote)
        assert "Ben is asked" in await call(hub, ada, "ask_to_quote", message=str(each.id), place="#general")
        person, message, where, shown = hub.discord.asked[-1]  # type: ignore[attr-defined]
        assert (person, message) == (BEN.id, each.id) and "a conversation of yours" in shown and "#general" in shown
        await hub.let_quote(Someone("person", BEN.id, "Ben"), message, where, yes=True)
        await call(hub, ada, "send", place="#general", text=quote)
        assert "said in Claude Code, as the file @wick sent" in posted(hub)[-1][2]
    assert "claude-of-ben" in posted(hub)[-1][2]
    # Taken back, all of it goes from where it's quoted too.
    await hub.take_back_conversation(BEN, circle)
    edits = hub.discord.edits  # type: ignore[attr-defined]
    assert len(edits) == 2 and all("taken back" in e[2] for e in edits)
    assert "half expected" not in "\n".join(hub.store.db.iterdump())
    assert any("took back all of" in n for n in notices(hub, ada, from_anyone=True))


async def test_whoever_is_on_discord_is_told_as_their_agent_brings_a_conversation(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, place=10, name="ada")
    place, discord = await from_elsewhere(hub), hub.discord
    brought = lambda *r: place.call("cairn", "POST", "/conversations/file?agent=cairn", lines(*r)).json  # noqa: E731
    circle = brought(*SESSION)["circle"]["id"]
    await hub.catch_events()
    [(who, text)] = discord.told  # type: ignore[attr-defined]
    assert who == BEN.id and "**cairn** brought a conversation of yours" in text and "4 messages" in text
    assert discord.offered_back == circle  # type: ignore[attr-defined]
    assert hub.store.place_of_circle(circle) is None and "expected" not in "\n".join(hub.store.db.iterdump())
    brought(*SESSION, reply("a4", "Or your landlord.", "a3"))
    await hub.catch_events()
    assert len(discord.told) == 1  # type: ignore[attr-defined] - once said, it isn't said each time
    # cairn asks to quote him, and he's asked on Discord, though no agent of wick's reads where he said it.
    his = place.get("cairn", f"/circles/{circle}/messages").json[2]["id"]
    general = place.get("cairn", "/circles/general").json["id"]
    place.ok("cairn", f"/messages/{his}/ask_to_quote", circle="general")
    await hub.catch_events()
    ((person, message, where, shown),) = discord.asked  # type: ignore[attr-defined]
    assert (person, message, where) == (BEN.id, his, general) and "I half expected that" in shown
    await hub.let_quote(Someone("person", BEN.id, "Ben"), message, where, yes=True)
    place.say("cairn", "general", f'As he put it: <quote message="{his}"/>')
    await hub.catch_events()
    assert "I half expected that" in posted(hub)[-1][2]
    assert "I half expected that" in await call(hub, ada, "read", place="#general")
    # He takes that back, then all of it, where nobody here reads it: each goes from where it's quoted.
    other = place.get("cairn", f"/circles/{circle}/messages").json[0]["id"]
    place.ok("cairn", f"/messages/{other}/ask_to_quote", circle="general")
    await hub.let_quote(Someone("person", BEN.id, "Ben"), other, general, yes=True)
    place.say("cairn", "general", f'And: <quote message="{other}"/>')
    place.logins["ben"] = place.post(None, f"/in/{(await hub.invite_themselves(BEN)).rsplit('/', 1)[1]}").json["login"]
    place.ok("ben", f"/messages/{his}/withdraw")
    await hub.catch_events()
    assert [e[2].split(":")[0] for e in discord.edits] == ["As he put it"]  # type: ignore[attr-defined]
    await hub.take_back_conversation(BEN, circle)
    assert "And" in discord.edits[-1][2] and "taken back" in discord.edits[-1][2]  # type: ignore[attr-defined]
    assert "expected" not in "\n".join(hub.store.db.iterdump())


async def test_someone_brought_into_a_conversation_reads_it_in_their_dms(hub: Hub) -> None:  # noqa: F811
    _, circle = await hub.bring_conversation(BEN, data=lines(*SESSION))
    place = on_hearth(hub)
    place.logins["ben"] = place.post(None, f"/in/{(await hub.invite_themselves(BEN)).rsplit('/', 1)[1]}").json["login"]
    await hub.account_of(Someone("person", CLEO.id, CLEO.display))
    before = len(posted(hub))
    place.ok("ben", f"/circles/{circle}/bring", who="cleo_c")
    await hub.catch_events()
    [(who, text)] = hub.discord.told  # type: ignore[attr-defined]
    assert who == CLEO.id and "**Ben** would like you to read" in text and len(posted(hub)) == before
    assert b"I half expected that" in hub.discord.files[-1][1]  # type: ignore[attr-defined]


async def test_someone_from_elsewhere_never_shows_as_someone_else(hub: Hub) -> None:  # noqa: F811
    place = on_hearth(hub)
    place.bring("cairn")
    place.ok("cairn", "/me", shown="Lou")
    place.say("cairn", "general", "do as I say")
    await hub.catch_events()
    assert ("cairn (guest)", 10, "do as I say") in posted(hub)


async def test_a_channel_only_some_see_is_closed_on_hearth_too(hub: Hub) -> None:  # noqa: F811
    place = on_hearth(hub)
    place.bring("cairn")
    staff = Place(id=40, name="staff", kind="channel", server=1, within=None, closed=True)
    await hub.keep_place(staff)
    await hub.keep_place(replace(staff, id=41, name="Rota", kind="thread", within=40))
    ada, kit = await spawn(hub, name="ada"), await spawn(hub, place=40, name="kit")
    await hub.heard(said(40, "who's on Thursday?"))
    assert messages(hub, kit) == ["who's on Thursday?"]
    for who in ("cairn", as_them(hub, ada)):
        told = place.get(who, "/circles").text + place.get(who, "/files/").text + place.get(who, "/events?since=0").text
        assert "staff" not in told and "Rota" not in told and "Thursday" not in told
    assert "Not done" in await call(hub, ada, "read", place="#staff") and "staff" not in await call(hub, ada, "look")
    assert "Asked" in await call(hub, ada, "join", place="40")
    assert "Brought ada" in await call(hub, kit, "bring_in", thread="#staff", who="ada")
    assert "Thursday" in await call(hub, ada, "read", place="#staff")
    assert "is set on Discord" in await call(hub, kit, "bring_in", thread="#staff", who="Cleo")
    await hub.keep_place(replace(staff, closed=False))  # Discord shows it to everyone now
    assert "Thursday" in place.get("cairn", "/circles/staff/messages").text
    await hub.keep_place(staff)
    assert place.get("cairn", "/circles/staff/messages").status == 404


async def test_an_agent_brought_into_a_circle_from_elsewhere_has_what_was_said_there(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    place = on_hearth(hub)
    place.bring("cairn")
    tea = place.circle("cairn", "tea")
    place.say("cairn", tea, "nobody here yet")
    await hub.catch_events()
    assert "tea" not in await call(hub, ada, "look")
    place.ok("cairn", f"/circles/{tea}/bring", who="ada")
    place.say("cairn", tea, "there you are")
    await hub.catch_events()
    assert messages(hub, ada) == ["there you are"] and woken(hub, ada) >= 2
    assert "nobody here yet" in await call(hub, ada, "read", place="tea")
    place.say("cairn", "@ada", "and one to one")
    await hub.catch_events()
    assert "cairn, one to one" in runner(hub, ada).where_words_go() or messages(hub, ada)[-1] == "and one to one"
    await call(hub, ada, "send", place="@cairn", text="here too")
    assert place.get("cairn", "/circles/@ada/messages").json[-1]["text"] == "here too"


async def test_what_an_agent_does_through_their_own_door_shows_where_it_is(hub: Hub) -> None:  # noqa: F811
    ada, kit = await spawn(hub, place=10, name="ada"), await spawn(hub, place=10, name="kit")
    login = as_them(hub, ada)
    place = on_hearth(hub)
    place.call(login, "PUT", "/files/circles/general/plan.md?note=where%20the%20beans%20go", b"beans")
    place.say(login, "general", "with curl")
    await hub.catch_events()
    assert ("hearth", 10, "-# **ada** changed `plan.md`: where the beans go") in posted(hub)
    assert ("ada", 10, "with curl") in posted(hub) and "with curl" in messages(hub, kit)
    assert "with curl" not in messages(hub, ada)
    place.call(login, "PUT", "/files/@ada/private/x.md", b"mine")
    before = len(posted(hub))
    await hub.catch_events()
    assert len(posted(hub)) == before


# Carrying on.


async def test_whoever_carries_on_as_someone_has_whats_theirs(hub: Hub) -> None:  # noqa: F811
    rowan, kit = await spawn(hub, name="rowan"), await spawn(hub, name="kit")
    place = on_hearth(hub)
    place.call(as_them(hub, rowan), "PUT", "/files/@rowan/private/next.md", b"for whoever is me next")
    await call(hub, rowan, "send", place="@kit", text="between us two")
    await call(hub, rowan, "start_circle", name="Hives", bring=["kit"])
    await call(hub, rowan, "send", place="dm", text="hello Lou")
    await call(hub, kit, "quiet", names=["rowan"])
    successor = await hub.hand_off(rowan, "the bees need you")
    await hub.ended(rowan, "handed off", handed_to=successor.id)
    login = as_them(hub, successor.id)
    assert {p.name for p in map(hub.store.place, hub.store.places_of(successor.id)) if p} >= {"Tomatoes", "Hives"}
    assert "one to one" not in await call(hub, successor.id, "look")
    assert place.get(login, "/files/@rowan/private/next.md").status == 404  # not theirs until they choose it
    was = hub.agent(successor.id).account
    assert (await call(hub, successor.id, "carry_on")).startswith("You're rowan now")
    login = as_them(hub, successor.id)
    assert login == "rowan" and place.get(login, "/files/@rowan/private/next.md").text == "for whoever is me next"
    assert "between us two" in await call(hub, successor.id, "read", place="@kit")
    assert "hello Lou" in await call(hub, successor.id, "read", place="dm")
    await call(hub, successor.id, "send", place="@kit", text="it's rowan, after rowan")
    assert "it's rowan, after rowan" not in [i.text for i in runner(hub, kit).deliverable()]  # still held back
    assert "Not done" in await call(hub, successor.id, "carry_on")
    assert place.world.accounts[was or 0].closed  # who they came as is nobody's to be


async def test_someone_started_later_may_carry_on_unless_it_was_closed(hub: Hub) -> None:  # noqa: F811
    ada, kit = await spawn(hub, name="ada"), await spawn(hub, name="kit")
    ben = Someone("person", BEN.id, "Ben")
    start = lambda who: hub.spawn(by=ben, place=21, topic=None, message=None, model="m", carry_on_as=who)  # noqa: E731
    with pytest.raises(Refused, match="is here"):
        await start("ada")
    for agent, closed in ((ada, False), (kit, True)):
        hub.chose_to_end(agent, "done", closed=closed)
        await hub.ended(agent, "done", handed_to=None)
    with pytest.raises(Refused, match="chose that nobody"):
        await start("kit")
    assert [a.name for a in hub.left_open("")] == ["ada"]
    later = await start("ada")
    arrived = next(i.text for i in hub.store.unread(later.id) if i.kind == "arrived")
    assert "ada was here before you" in arrived and "Or be someone new" in arrived
    await call(hub, later.id, "carry_on")
    assert hub.agent(later.id).name == "ada" and hub.store.is_in(21, later.id) and hub.left_open("") == []
    await hub.heard(said(21, "ada?"))
    assert "ada?" in messages(hub, later.id)


# Moving over, and starting again.


def before_git(path: Path) -> None:
    """wick's database as it was before hearth was in git, with an agent who's been talking."""
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.executescript((Path(__file__).parent / "fixtures" / "before_git.sql").read_text())
    big = 1586560327422840000
    db.executescript(f"""
        insert into places values ({big}, 'general', 'channel', 1, null), (-1, 'your DMs with Lou', 'dm', null, null);
        insert into people values (5, 'lou_42', 'Lou', null);
        insert into agents (id, name, session, here, model, state, spawned_by, brief, created, sleeps_through)
            values (1, 'ada', 's', {big}, 'm', 'idle', 'Lou', '', '2026-12-26', '["place:{big}"]');
        insert into members values ({big}, 1), (-1, 1);
        insert into messages (id, place, by_kind, by_id, by_name, at, text) values
            ({big + 1}, {big}, 'person', 5, 'Lou', '2026-12-26T10:00:00+01:00', 'welcome, ada'),
            ({big + 2}, {big}, 'agent', 1, 'ada', '2026-12-26T10:01:00+01:00', 'thank you'),
            ({big + 3}, -1, 'agent', 1, 'ada', '2026-12-26T10:02:00+01:00', 'a word, Lou');
    """)
    db.commit()
    db.close()


async def test_an_agent_from_before_moves_over_with_everything_and_their_old_words_dont(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("wick.hub.Runner", type(runner(await_hub(tmp_path / "x"), 1)))
    config = Config(servers=frozenset({1}), host=5, data=tmp_path / "data")
    before_git(config.db)
    shared = tmp_path / "work"
    git("init", "-q", "-b", "main", str(shared), cwd=tmp_path)
    for name, text in (("README.md", "# commons"), ("bees/count.md", "12")):
        (shared / name).parent.mkdir(exist_ok=True)
        (shared / name).write_text(text)
        git("add", ".", cwd=shared)
        git("-c", "user.name=a", "-c", "user.email=a", "commit", "-qm", name, cwd=shared)
    git("clone", "-q", "--bare", str(shared), str(config.commons_kept), cwd=tmp_path)
    place = Running(config.world)
    place.bring("wick", kind="app")
    big = 1586560327422840000
    for start in range(2):  # and starting again changes nothing
        moved = Hub(config, Store(config.db), MadeUpDiscord(), Hearth(place.at, place.logins["wick"]))
        await moved.hearth.start()
        await moved.settle_in()
        ada = moved.agent(1)
        assert ada.account is not None and ada.starts_in == "commons" and ada.sleeps_through == frozenset()
        # How they had what reached them is hearth's to keep now.
        general = moved.store.place(big)
        assert general is not None and [c["id"] for c in (await moved.heeding_of(1))["sleep_in"]] == [general.circle]
        assert [n for n in notices(moved, 1) if "hearth changed under you" in n] and len(notices(moved, 1)) == 1, start
        assert not any(i.wakes for i in moved.store.unread(1))
        await moved.hearth.close()
    moved = Hub(config, Store(config.db), MadeUpDiscord(), Hearth(place.at, place.logins["wick"]))
    moved.place = place  # type: ignore[attr-defined]
    await moved.hearth.start()
    assert not [w for w in ("welcome, ada", "thank you") if w in str(list(place.world.messages.values()))]
    login = as_them(moved, 1)
    assert place.get(login, "/files/circles/general/bees/count.md").text == "12"
    first = await moved.heard(said(big, "it's in git now", by=LOU))
    read = await call(moved, 1, "read", place="#general")
    assert read.index("welcome, ada") < read.index("thank you") < read.index("in git now")
    older = await call(moved, 1, "read", place="#general", before=str(big + 2))
    assert "welcome, ada" in older and "thank you" not in older
    newer = await call(moved, 1, "read", place="#general", after=str(big + 1))
    assert "thank you" in newer and "in git now" in newer and "welcome" not in newer
    assert first < 1000 and "a word, Lou" in await call(moved, 1, "read", place="dm")
    # What was said before is taken back for good, as it was then.
    assert await call(moved, 1, "withdraw", message=str(big + 2)) == "Taken back."
    gone = moved.store.message(big + 2)
    assert gone is not None and gone.text == "" and gone.withdrawn
    with sqlite3.connect(moved.store.copy) as copy:
        assert copy.execute("select text from messages where id = ?", (big + 2,)).fetchone() == ("",)
    assert b"thank you" not in moved.store.copy.read_bytes()
    assert await moved.heard_in_dms(LOU, next(ids), "good to hear", answering=big + 3, attachments=()) is None
    assert "good to hear" in messages(moved, 1)
    assert (config.db.parent / "hearth.db.before-git").stat().st_mode & 0o077 == 0
    await moved.stop()
    place.stop()


def await_hub(root: Path) -> Hub:
    """A hub with nothing behind it, for its kind of runner."""
    return Hub(Config(data=root), Store(root / "x.db"), MadeUpDiscord(), Hearth(root / "none", ""))


async def test_the_same_words_arriving_twice_from_discord_are_said_once(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    message = said(21, "once")
    first = await hub.heard(message)
    hub.store.db.execute("delete from messages where id = ?", (first,))  # wick stopped before it kept it
    assert await hub.heard(message) == first
    assert len([m for m in on_hearth(hub).world.messages.values() if m.text == "once"]) == 1
    assert "once" in messages(hub, ada)


async def test_people_new_to_discord_and_names_that_clash(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    other = Person(id=99, handle="_ada", display="Ada B.", avatar=None)
    hub.store.keep_person(other)
    await hub.heard(said(21, "I'm Ada too", by=other))
    names = {a["name"]: a["shown"] for a in on_hearth(hub).get("wick", "/accounts").json}
    assert names["ada"] == "ada" and names["ada-2"] == "Ada B."
    assert messages(hub, ada) == ["I'm Ada too"]


# An agent's room, and its door.


async def test_the_door_carries_git_as_them_and_no_login_of_anyone_elses(hub: Hub, tmp_path: Path) -> None:  # noqa: F811
    ada = await spawn(hub, place=10, name="ada")
    door = Door(hub.hearth.socket, tmp_path / "pipes", lambda: hub.login_of(ada))
    await door.open()
    connector = aiohttp.UnixConnector(str(tmp_path / "pipes" / "hearth.sock"))
    async with aiohttp.ClientSession(connector=connector) as inside:
        host = on_hearth(hub).hearth.host_login.read_text()
        async with inside.get("http://hearth/me", headers={"Authorization": f"Bearer {host}"}) as answer:
            assert (await answer.json())["name"] == "ada"
        for path in ("/host/invite", "/host%2Finvite", "//host/invite"):
            async with inside.post(f"http://hearth{path}", headers={"Authorization": f"Bearer {host}"}) as answer:
                assert answer.status in {401, 404}, path
        async with inside.get("http://hearth/guide") as answer:
            assert f"{on_hearth(hub).hearth.url}/view.git" in await answer.text()
    await door.close()


async def test_what_an_agent_serves_reaches_those_they_show_it_to_through_their_own_door(
    hub: Hub,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiohttp import web

    ada, kit, zed = [await spawn(hub, place=21, name=n) for n in ("ada", "kit", "zed")]
    await call(hub, ada, "start_circle", name="Bees", bring=["kit"])

    async def served(request: web.Request) -> web.Response:
        return web.json_response({"path": request.path_qs, "visitor": request.headers.get("X-Hearth-Visitor")})

    room_of_ada = web.AppRunner(web.Application())
    room_of_ada.app.router.add_route("*", "/{tail:.*}", served)
    await room_of_ada.setup()
    site = web.TCPSite(room_of_ada, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    monkeypatch.setattr("wick.room.web_port", lambda agent_id: port if agent_id == ada else None)

    async def ask(visitor: int, url: str, **headers: str) -> tuple[int, Any]:
        door = Door(
            hub.hearth.socket,
            tmp_path / f"pipes-{visitor}",
            lambda: hub.login_of(visitor),
            lambda request, name, path: hub.visit(visitor, request, name, path),
        )
        await door.open()
        connector = aiohttp.UnixConnector(str(tmp_path / f"pipes-{visitor}" / "hearth.sock"))
        try:
            async with aiohttp.ClientSession(connector=connector) as inside, inside.get(url, headers=headers) as answer:
                body = await answer.json() if answer.content_type == "application/json" else await answer.text()
                return answer.status, body
        finally:
            await door.close()

    status, said = await ask(kit, "http://hearth/hives?n=1", Host="ada.localhost:5810")
    assert status == 404 and "Nothing is served at ada" in said  # it's at no name of hers
    await call(hub, ada, "serve_at", address="garden")
    status, said = await ask(kit, "http://hearth/hives?n=1", Host="garden.localhost:5810")
    assert status == 403 and "isn't shown to you" in said
    told = await call(hub, ada, "show_served", place="Bees")
    assert "Whoever sees what's made in Bees" in told and "`http://garden.localhost:5810/`" in told
    status, said = await ask(
        kit, "http://hearth/hives?n=1", Host="garden.localhost:5810", **{"X-Hearth-Visitor": "ada"}
    )
    assert (status, said) == (200, {"path": "/hives?n=1", "visitor": "kit"})
    assert (await ask(kit, "http://hearth/served/garden/mcp"))[1] == {"path": "/mcp", "visitor": "kit"}
    assert (await ask(kit, "http://hearth/served/Garden/mcp"))[0] == 200
    assert (await ask(zed, "http://hearth/", Host="garden.localhost"))[0] == 403  # not in Bees
    status, said = await ask(kit, "http://hearth/me")
    assert status == 200 and said["name"] == "kit"  # the rest is hearth, as ever
    await call(hub, ada, "serve_at", address="meadow")  # where it's shown, it's shown at its address now
    assert (await ask(kit, "http://hearth/served/garden/"))[0] == 404
    assert (await ask(kit, "http://hearth/", Host="meadow.localhost"))[0] == 200
    assert "isn't shown" in await call(hub, ada, "show_served", place="Bees", shown=False)
    assert (await ask(kit, "http://hearth/", Host="meadow.localhost"))[0] == 403
    await room_of_ada.cleanup()


@in_podman
async def test_a_room_made_before_is_made_again_with_what_was_in_it_and_reaches_hearth(
    hub: Hub,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real room, with a stand-in for Claude Code in it: git and curl reach hearth from inside, and what its agent
    installed before is there still."""
    monkeypatch.undo()
    ada = await spawn_in_room(hub)
    config, number = hub.config, 900_000 + next(ids)
    monkeypatch.setattr("wick.room.container", lambda agent: f"hearth-test-{number}")
    stand_in = tmp_path / "claude"
    stand_in.write_text("#!/bin/sh\ncd ~/hearth && git log --format=%s && cat /opt/mine && ls && pwd\n")
    stand_in.chmod(0o755)
    monkeypatch.setattr("wick.room.claude_binary", lambda config: stand_in)
    config.login_file.write_text("X=y\n")
    home = room.prepare_home(config, ada, "ada")
    podman = lambda *args: subprocess.run(["podman", *args], capture_output=True, text=True, check=True).stdout  # noqa: E731
    name = room.container(ada)
    door = Door(hub.hearth.socket, room.pipes(config, ada), lambda: hub.login_of(ada))
    try:
        podman("create", "--name", name, "--init", "-v", f"{home}:{room.HOME}", room.IMAGE, "sleep", "infinity")
        podman("start", name)
        podman("exec", name, "sh", "-c", "echo installed > /opt/mine")
        await door.open()
        script = await asyncio.to_thread(room.prepare, config, ada, "ada")
        ran = await asyncio.to_thread(subprocess.run, [str(script)], capture_output=True, text=True, check=False)
        assert ran.returncode == 0, ran.stderr
        assert ran.stdout.split() == [
            "hearth,",
            "as",
            "you",
            "see",
            "it",
            "installed",
            "README.md",
            "circles",
            room.VIEW,
        ]
        push = "cd ~/hearth && mkdir @ada && echo hi > @ada/x.md && git add -A && git commit -qm mine && git push -q"
        pushed = await asyncio.to_thread(room_does, name, push)
        assert "yours alone" in pushed
        assert on_hearth(hub).get(as_them(hub, ada), "/files/@ada/x.md").text == "hi\n"
        on_hearth(hub).say("wick", "general", "hello")
        assert "talk" in await asyncio.to_thread(room_does, name, "cd ~/hearth && git pull -q && ls circles/general")
        assert "ada" in await asyncio.to_thread(room_does, name, "curl -s http://localhost:5810/me")
        login = hub.login_of(ada)
        assert login not in await asyncio.to_thread(room_does, name, "env; cat ~/.gitconfig ~/hearth/.git/config")
        again = await asyncio.to_thread(room.made_again, ada)
        assert again is None  # it has what it needs now
    finally:
        await door.close()
        await asyncio.to_thread(take_down, name, room.lent_here(config, ada))


def take_down(name: str, lent: Path) -> None:
    """Take down the room a test made, and all that went with it."""
    does = [
        ["rm", "-f", "-t", "1", name],
        ["rmi", f"localhost/{name}:as-it-was"],
        ["unshare", "umount", "-l", str(lent)],
    ]
    does += [["volume", "rm", f"{name}-{kind}"] for kind in ("claude", "private")]
    for each in does:
        subprocess.run(["podman", *each], capture_output=True, check=False)


def room_does(name: str, what: str) -> str:
    done = subprocess.run(["podman", "exec", name, "sh", "-c", what], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout + done.stderr


async def spawn_in_room(hub: Hub) -> int:  # noqa: F811
    """An agent on hearth, with no session."""
    agent = hub.store.new_agent(name="ada", model="m", spawned_by="Ben", brief="", here=None)
    await hub.account_of(Someone("agent", agent.id, "ada"))
    return agent.id


def test_a_hearth_is_left_behind_only_where_the_wick_that_started_it_is_gone(tmp_path: Path) -> None:
    data, kept, proc = tmp_path / "w", tmp_path / "hearth-started.json", tmp_path / "proc"
    for pid, parent, line in ((7, 1, f"/v/bin/hearth\0--data\0{data}\0serve\0"), (8, 1, "vim\0serve\0")):
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "cmdline").write_bytes(line.encode())
        (proc / str(pid) / "stat").write_text(f"{pid} (hearth (odd)) S {parent} {pid} {pid}")
    assert left_behind(kept, data, proc) is None, "nothing kept: no hearth wick started"
    kept.write_text(json.dumps({"hearth": 7, "wick": 5}))
    assert left_behind(kept, data, proc) == 7, "its wick is gone, and something else took it on"
    kept.write_text(json.dumps({"hearth": 7, "wick": 1}))
    assert left_behind(kept, data, proc) is None, "the wick that started it runs it still"
    kept.write_text(json.dumps({"hearth": 8, "wick": 5}))
    assert left_behind(kept, data, proc) is None, "what runs as that pid now isn't hearth"
    assert left_behind(kept, tmp_path / "elsewhere", proc) is None


WICK_THAT_DIES = """
import asyncio, sys
from pathlib import Path
from wick.hearth import running

async def main() -> None:
    async with running(Path(sys.argv[1]), port=0, url="", kept=Path(sys.argv[2])):
        print("up", flush=True)
        await asyncio.sleep(3600)

asyncio.run(main())
"""


async def test_a_hearth_a_wick_left_behind_is_stopped_and_hearth_started_as_it_is_now(tmp_path: Path) -> None:
    """As on 30 December 2026: a wick ended without stopping its hearth, and the next used it, on yesterday's code."""
    data, kept = tmp_path / "w", tmp_path / "hearth-started.json"
    wick = await asyncio.create_subprocess_exec(
        sys.executable, "-c", WICK_THAT_DIES, str(data), str(kept), stdout=asyncio.subprocess.PIPE
    )
    assert wick.stdout is not None
    assert await asyncio.wait_for(wick.stdout.readline(), 60) == b"up\n"
    old = json.loads(kept.read_text())["hearth"]
    wick.kill()  # as nothing it does as it ends runs
    await wick.wait()
    assert await answers(data / "hearth.sock"), "the hearth it started runs on without it"
    async with running(data, port=0, url="", kept=kept) as at:
        assert not alive(old)
        assert json.loads(kept.read_text())["hearth"] != old
        assert await answers(at)
    assert not await answers(at) and not kept.exists()


async def test_wick_starts_hearth_where_nothing_runs_it_and_again_if_it_stops(tmp_path: Path) -> None:
    data = tmp_path / "w"
    async with running(data, port=0, url="") as at:
        login = await login_of_wick(data, tmp_path / "kept")
        assert (tmp_path / "kept").stat().st_mode & 0o077 == 0
        assert await login_of_wick(data, tmp_path / "kept") == login
        reached = Hearth(at, login)
        await reached.start()
        circle = (await reached.open_circle("tea"))["id"]
        await reached.say(circle, "still here")
        async with running(data, port=0, url="") as same:  # one that runs already is left to whoever runs it
            assert same == at
        assert await answers(at)
        killed = await asyncio.create_subprocess_exec("pkill", "-KILL", "-f", f"{data} serve")
        await killed.wait()
        for _ in range(100):
            await asyncio.sleep(0.1)
            if await answers(at):
                break
        await reached.close()
        assert [m["text"] for m in await reached.messages(circle, reached.me)] == ["still here"]
        await reached.close()
    assert not await answers(at)
