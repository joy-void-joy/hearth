"""Spotify, as each person lends their own: whose login runs what, and what they're told. With a made-up `wick.spotctl`,
and no Spotify."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from test_bot import bot, used  # noqa: F401 - `bot` is a fixture
from test_hub import BEN, CLEO, account, hub, posted, spawn  # noqa: F401 - `hub` is a fixture
from test_words import Agent, ada  # noqa: F401 - `ada` is a fixture

from wick import spotify
from wick.bot import Address, Bot
from wick.hearth import Refused
from wick.hub import Hub
from wick.spotify import offered_as
from wick.store import Person, Someone

SPOTCTL = '''
import json, os, sys
from pathlib import Path

at = Path(os.environ["SPOTIFY_FOLDER"])
if sys.argv[1] == "server":
    from mcp.server import MCPServer
    server = MCPServer("spotify")

    @server.tool()
    def whoami() -> str:
        """Whose this is."""
        kept = at / "session.json"
        if not kept.exists():
            return os.environ["SPOTIFY_WHOSE"] + "'s Spotify isn't connected any more."
        return f"{json.loads(kept.read_text())['name']} {os.environ['SPOTIFY_WHOSE']} {'DISCORD_TOKEN' in os.environ}"

    server.run()
elif sys.argv[2] == "begin":
    look = "look" if "--read-only" in sys.argv else "change"
    state = sys.argv[sys.argv.index("--client-id") + 1] + at.name
    print(json.dumps({"client_id": "c", "verifier": "v" + at.name, "state": state, "url": f"https://spotify.example/{look}/{state}"}))
else:
    given = json.load(sys.stdin)
    if given["state"] not in given["address"]:
        sys.exit("spotctl: That address is from another login.")
    name = given["address"].rsplit("=", 1)[1]
    (at / "session.json").write_text(json.dumps({"name": name}))
    print(json.dumps({"display_name": name, "id": name.lower(), "can_change": "look" not in given["url"]}))
'''


@pytest.fixture(autouse=True)
def made_up_spotctl(hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    (tmp_path / "spotctl.py").write_text(SPOTCTL)
    object.__setattr__(hub.config, "spotify_client_id", "app")
    monkeypatch.setattr(
        "wick.spotify.Spotify.command", lambda self, program: [sys.executable, str(tmp_path / "spotctl.py"), program]
    )
    monkeypatch.setenv("DISCORD_TOKEN", "never theirs")


async def connects(hub: Hub, person: Person, *, can_change: bool = False) -> None:  # noqa: F811
    link = await hub.spotify_begin(person, can_change=can_change, client_id=None)
    await hub.spotify_finish(
        person, f"http://127.0.0.1:8899/callback?state={link.rsplit('/', 1)[1]}&code={person.display}"
    )


async def name_of(hub: Hub, person: Person) -> str:  # noqa: F811
    of = await hub.account_of(Someone("person", person.id, person.display))
    return offered_as(await hub.account_name(of))


async def test_each_takes_up_the_login_of_whoever_lent_it_and_no_other(ada: Agent) -> None:  # noqa: F811
    hub = ada.hub  # noqa: F811
    for person in (BEN, CLEO):
        await connects(hub, person)
        await hub.spotify_offer(person, place=21, agent=None)
    names = [await name_of(hub, person) for person in (BEN, CLEO)]
    for name, person in zip(names, (BEN, CLEO), strict=True):
        servers, unstarted = await ada.begins(**{name: {"type": "offered"}})
        assert unstarted == [] and servers[name]["type"] == "sdk"
        # Its own login, whose it is said to be, and nothing of wick's.
        assert (await ada.tools["whoami"]({}))["content"][0]["text"] == f"{person.display} {person.display} False"
        await ada.rests()
    folders = sorted((hub.config.data / "spotify").iterdir())
    assert len(folders) == 2 and all(f.stat().st_mode & 0o077 == 0 for f in folders)


async def test_nobody_offers_another_persons_by_its_name(ada: Agent) -> None:  # noqa: F811
    hub = ada.hub  # noqa: F811
    await connects(hub, BEN)
    name = await name_of(hub, BEN)
    kit = await spawn(hub, name="kit")
    tomatoes = hub.store.place(21)
    assert tomatoes is not None
    await hub.offer(kit, tomatoes, name, about="", folder=None, command=[])
    servers, _ = await ada.begins(**{name: {"type": "offered"}})
    assert servers[name] == {"type": "http", "url": "http://localhost:5810/served/kit/mcp"}  # kit's own, whatever it is
    await hub.take_back_offer(kit, tomatoes, name)
    await hub.offer(kit, tomatoes, "spotify-kit", about="", folder=None, command=[])
    servers, _ = await ada.begins(**{"spotify-kit": {"type": "offered"}})
    assert servers["spotify-kit"]["type"] == "http"  # an agent's is what they serve, by whatever name
    cleos = await hub.account_of(Someone("person", CLEO.id, CLEO.display))
    circle = await hub.circle_of(21)
    await hub.hearth.ask("POST", f"/circles/{circle}/join", by=cleos)
    await hub.hearth.ask("POST", f"/circles/{circle}/offers", {"name": name}, by=cleos)
    servers, unstarted = await ada.begins(**{name: {"type": "offered"}})
    assert servers == {} and "from somewhere no room here reaches" in unstarted[0]
    assert ada.runner.running == []


async def test_only_whoever_began_a_login_ends_it_and_only_in_time(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    link = await hub.spotify_begin(BEN, can_change=False, client_id="mine")
    assert "/look/mine" in link
    landed = f"http://127.0.0.1:8899/callback?state={link.rsplit('/', 1)[1]}&code=Ben"
    with pytest.raises(Refused, match="no login under way"):
        await hub.spotify_finish(CLEO, landed)
    with pytest.raises(Refused, match="from another login"):
        await hub.spotify_finish(BEN, "http://127.0.0.1:8899/callback?state=other&code=Ben")
    now, places = await hub.spotify_finish(BEN, landed)  # a wrong paste doesn't end it
    assert (now.shown, now.can_change, places) == ("Ben", False, 0)
    with pytest.raises(Refused, match="no login under way"):
        await hub.spotify_finish(BEN, landed)
    await hub.spotify_begin(BEN, can_change=False, client_id=None)
    monkeypatch.setattr(spotify, "BEGUN_FOR", -1.0)
    with pytest.raises(Refused, match="ten minutes"):
        await hub.spotify_finish(BEN, landed)
    for wrong in ("no spaces please", "--read-only", "a" * 65):
        with pytest.raises(Refused, match="client ID"):
            await hub.spotify_begin(BEN, can_change=False, client_id=wrong)
    object.__setattr__(hub.config, "spotify_client_id", "")
    with pytest.raises(Refused, match="takes one of yours"):
        await hub.spotify_begin(BEN, can_change=False, client_id=None)
    assert "/look/mine" in await hub.spotify_begin(BEN, can_change=False, client_id="mine")


async def test_disconnecting_stops_it_at_once_everywhere(ada: Agent) -> None:  # noqa: F811
    hub = ada.hub  # noqa: F811
    with pytest.raises(Refused, match="isn't connected"):
        await hub.spotify_offer(BEN, place=21, agent=None)
    await connects(hub, BEN)
    name = await name_of(hub, BEN)
    await hub.spotify_offer(BEN, place=21, agent=None)
    where, _ = await hub.spotify_offer(BEN, place=None, agent="ada")
    assert where == "your one-to-one with ada"
    circle = await hub.circle_of(21)
    await ada.begins(**{name: {"type": "offered", "in": str(circle)}})
    assert await hub.spotify_disconnect(BEN) is True
    # An agent in the middle of a turn, whose server is running still, has nothing to use.
    assert "isn't connected any more" in (await ada.tools["whoami"]({}))["content"][0]["text"]
    assert [o for o in await hub.offers_for(ada.id) if o["name"] == name] == []
    assert not list((hub.config.data / "spotify").iterdir())
    await hub.catch_events()
    assert ada.runner.wants_restart()
    assert await hub.spotify_disconnect(BEN) is False


async def test_connecting_again_changes_what_is_offered_already_and_says_so(ada: Agent) -> None:  # noqa: F811
    hub = ada.hub  # noqa: F811
    await connects(hub, BEN)
    name = await name_of(hub, BEN)
    await hub.spotify_offer(BEN, place=21, agent=None)
    await ada.begins(**{name: {"type": "offered", "words": True}})
    await ada.rests()
    (before,) = ada.runner.running
    (offer,) = [o for o in await hub.offers_for(ada.id) if o["name"] == name]
    assert offer["about"].startswith("Ben's own Spotify, lent by Ben") and "change nothing" in offer["about"]
    await connects(hub, BEN, can_change=True)
    (offer,) = [o for o in await hub.offers_for(ada.id) if o["name"] == name]
    assert "what plays is on their devices" in offer["about"]
    await hub.catch_events()
    await ada.runner.keep_up()
    assert ada.runner.running[0] is not before  # it has the tools of the login as it is now


async def command(bot: Bot, name: str, *args: Any, **how: Any) -> str:  # noqa: F811
    interaction, _ = used(place=21, kind=discord.Thread)
    group: Any = bot.tree.get_command("spotify")
    await group.get_command(name).callback(interaction, *args, **how)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    (sent,) = interaction.followup.send.await_args_list
    assert sent.kwargs["ephemeral"] is True  # nobody else sees any of it
    return sent.args[0]


async def test_what_someone_reads_as_they_connect_offer_and_take_back(bot: Bot) -> None:  # noqa: F811
    bot.keep_channel = AsyncMock()  # type: ignore[attr-defined]
    said = await command(bot, "connect")
    assert "change nothing" in said and "who runs it, could read it" in said and "won't load" in said
    assert "<https://spotify.example/look/" in said and len(said) <= 2000
    assert "**play, queue and change them too**" in await command(bot, "connect", can_change=True)
    link = await bot.hub.spotify_begin(BEN, can_change=False, client_id=None)
    dialog = Address(bot.hub)
    dialog.address = Mock(__str__=lambda _: f"http://127.0.0.1:8899/callback?state={link.rsplit('/', 1)[1]}&code=*Ben*")
    user = Mock(id=BEN.id, display_name=BEN.display, display_avatar=Mock(url="https://cdn.example/ben.png"))
    user.name = BEN.handle
    said = await dialog.said(user)
    assert "Connected, as **\\*Ben\\***" in said and "Nobody has it yet" in said
    assert "Offered in <#21>, as `spotify-" in await command(bot, "offer")
    assert "Taken back from 1 place." in await command(bot, "take_back")
    assert "weren't offering it" in await command(bot, "take_back")
    assert "nobody has your Spotify any more" in await command(bot, "disconnect")
    assert "wasn't connected here" in await command(bot, "disconnect")


def test_what_its_offered_as_is_a_name_a_server_may_have() -> None:
    assert offered_as("ana") == "spotify-ana"
    assert offered_as("Ünïcode name!") == "spotify-n-code-name"
    assert offered_as("…") == "spotify-someone"
    assert len(offered_as("a" * 60)) == 32
