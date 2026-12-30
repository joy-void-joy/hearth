"""Spotify, as each person lends their own: whose login runs what, and what they're told. With a made-up `wick.spotctl`,
and no Spotify."""

from __future__ import annotations

import dataclasses

import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import discord
import pytest
import pytest_asyncio
from aiohttp import DummyCookieJar
from aiohttp.test_utils import TestClient, TestServer
from multidict import CIMultiDictProxy
from test_bot import bot, used  # noqa: F401 - `bot` is a fixture
from test_hub import BEN, CLEO, account, hub, posted, spawn  # noqa: F401 - `hub` is a fixture
from test_words import Agent, ada  # noqa: F401 - `ada` is a fixture

from wick import spotify
from wick.bot import Address, Bot
from wick.hearth import Refused
from wick.hub import Hub
from wick.spotify import offered_as
from wick.store import Person, Someone
from wick.web import Visitors

type Browse = Callable[..., Awaitable[tuple[int, str, CIMultiDictProxy[str]]]]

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
    if "error=" in given["address"]:
        sys.exit("spotctl: Spotify login failed: access_denied.")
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
    await hub.serve_at(kit, "kits")
    await hub.offer(kit, tomatoes, name, about="", folder=None, command=[])
    servers, _ = await ada.begins(**{name: {"type": "offered"}})
    assert servers[name] == {
        "type": "http",
        "url": "http://localhost:5810/served/kits/mcp",
    }  # kit's own, whatever it is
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
    assert ada.runner.servers_changed()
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


# Where people's browsers reach wick, Spotify leads them to a page of its own, which ends the login.

AT = "https://connect.pages.example.org"


@pytest_asyncio.fixture
async def pages(hub: Hub) -> AsyncIterator[Browse]:  # noqa: F811
    hub.config = hub.spotify.config = dataclasses.replace(hub.config, pages_url="https://pages.example.org")
    async with TestClient(TestServer(Visitors(hub).app()), cookie_jar=DummyCookieJar()) as client:

        async def browse(
            method: str, url: str, cookie: str = "", origin: str | None = None, host: str | None = None
        ) -> tuple[int, str, CIMultiDictProxy[str]]:
            headers = {"Host": host or AT.removeprefix("https://")}
            headers |= {"Cookie": cookie} if cookie else {}
            headers |= {"Origin": origin} if origin else {}
            got = await client.request(method, url.removeprefix(AT), headers=headers, allow_redirects=False)
            return got.status, await got.text(), got.headers

        yield browse


async def goes_on(browse: Browse, link: str) -> tuple[str, str]:
    """Someone opening a link, and going on from it: what their browser carries then, and where Spotify leads them back."""
    status, _, headers = await browse("POST", link, origin=AT)
    assert status == 303
    return headers["Set-Cookie"].split(";")[0], f"{AT}/spotify?code=c&state={headers['Location'].rsplit('/', 1)[1]}"


async def test_a_login_ends_on_the_page_spotify_leads_back_to(hub: Hub, pages: Browse) -> None:  # noqa: F811
    link = await hub.spotify_begin(BEN, can_change=False, client_id=None)
    assert link.startswith(f"{AT}/spotify?ticket=")
    for _ in range(2):  # looked at, as a preview of it does, it begins nothing, and stays good
        status, said, headers = await pages("GET", link)
        assert status == 200 and "is connected to <b>Ben</b> (@ben on Discord)" in said
        assert "If that isn't you, close this page" in said and "change nothing" in said and "Lou, who runs it" in said
        assert headers["Cache-Control"] == "no-store" and headers["Referrer-Policy"] == "no-referrer"
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"] and "Set-Cookie" not in headers
    assert (await pages("POST", link, origin="https://elsewhere.example"))[0] == 403
    assert (await pages("GET", f"{AT}/spotify?ticket=another"))[0] == 404
    assert (await pages("GET", f"{AT}/else"))[0] == 404
    status, _, headers = await pages("POST", link, origin=AT)
    assert status == 303 and headers["Location"].startswith("https://spotify.example/look/")
    cookie = headers["Set-Cookie"]
    assert cookie.startswith("__Host-") and "Secure" in cookie and "HttpOnly" in cookie and "Domain" not in cookie
    carried, back = await goes_on(pages, link)
    of = await hub.account_of(Someone("person", BEN.id, BEN.display))
    status, said, _ = await pages("GET", back)  # another browser, which never went on from the page
    assert status == 403 and "no login under way" in said and hub.spotify.connected(of) is None
    status, said, headers = await pages("GET", back, cookie=carried)
    assert status == 200 and "is connected to Ben. Nobody has it yet" in said and "/spotify offer" in said
    assert "Max-Age=0" in headers["Set-Cookie"]
    assert hub.spotify.connected(of) is not None
    assert (await pages("GET", back, cookie=carried))[0] == 403  # once


async def test_nobodys_login_ends_as_anothers(hub: Hub, pages: Browse) -> None:  # noqa: F811
    bens, back_to_ben = await goes_on(pages, await hub.spotify_begin(BEN, can_change=False, client_id=None))
    cleos, _ = await goes_on(pages, await hub.spotify_begin(CLEO, can_change=False, client_id=None))
    status, said, _ = await pages("GET", back_to_ben, cookie=cleos)
    assert status == 400 and "from another login" in said
    accounts = [await hub.account_of(Someone("person", p.id, p.display)) for p in (BEN, CLEO)]
    assert [hub.spotify.connected(a) for a in accounts] == [None, None]
    assert (await pages("GET", back_to_ben, cookie=bens))[0] == 200
    assert hub.spotify.connected(accounts[0]) is not None and hub.spotify.connected(accounts[1]) is None


async def test_a_link_lapses_and_a_newer_one_replaces_it(
    hub: Hub,  # noqa: F811
    pages: Browse,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    older = await hub.spotify_begin(BEN, can_change=False, client_id=None)
    link = await hub.spotify_begin(BEN, can_change=True, client_id=None)
    assert (await pages("GET", older))[0] == 404
    assert "<b>and play, queue and change them</b>" in (await pages("GET", link))[1]
    carried, back = await goes_on(pages, link)
    status, said, _ = await pages("GET", back.replace("code=c", "error=access_denied"), cookie=carried)
    assert status == 400 and "access_denied" in said
    monkeypatch.setattr(spotify, "BEGUN_FOR", -1.0)
    assert (await pages("GET", link))[0] == 404 and (await pages("GET", back, cookie=carried))[0] == 403


async def test_what_someone_calls_themselves_is_only_words_there(hub: Hub, pages: Browse) -> None:  # noqa: F811
    odd = dataclasses.replace(BEN, display="<script>alert(1)</script>", handle='"><b>x')
    link = await hub.spotify_begin(odd, can_change=False, client_id=None)
    said = (await pages("GET", link))[1]
    assert "<script" not in said and "&lt;script&gt;" in said and '"><b>x' not in said
    carried, back = await goes_on(pages, link)
    assert "<script" not in (await pages("GET", back, cookie=carried))[1]


async def test_that_address_is_wicks_whatever_an_agent_goes_by(hub: Hub, pages: Browse) -> None:  # noqa: F811
    await spawn(hub, name="connect")
    link = await hub.spotify_begin(BEN, can_change=False, client_id=None)
    assert (await pages("GET", link))[0] == 200 and (await pages("GET", f"{AT}/"))[0] == 404
    asked = "/_hearth/ask?domain=connect.pages.example.org"  # so the proxy can have a certificate for it
    assert (await pages("GET", asked, host="127.0.0.1:8801"))[0] == 200
    assert (await pages("GET", link.replace(AT, ""), host="ada.pages.example.org"))[0] == 401


async def test_the_link_is_all_someone_is_given_where_a_page_ends_it(bot: Bot, pages: Browse) -> None:  # noqa: F811
    said = await command(bot, "connect")
    assert (
        f"[Connect your Spotify](<{AT}/spotify?ticket=" in said
        and "whoever opens it connects their Spotify to you" in said
    )
    assert "won't load" not in said and "paste" not in said and len(said) <= 2000
    object.__setattr__(bot.hub.config, "spotify_client_id", "")
    assert f"with `{AT}/spotify` as its redirect" in await command(bot, "connect")
