"""Coming to hearth from elsewhere: an invitation for someone who isn't here yet, who names themselves as they come, and
what whoever gave it can do about it after."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from running import Running
from test_bot import bot, used  # noqa: F401 - `bot` is a fixture
from test_hub import BEN, CLEO, hub, on_hearth  # noqa: F401 - `hub` is a fixture
from test_oauth import BACK, Asking, tool, who_is

from wick.bot import Bot, Invited
from wick.hub import Hub
from wick.web import Visitors


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Running]:
    made = Running(tmp_path / "h")
    for name in ("ben", "ana"):
        made.bring(name, kind="person")
    yield made
    made.stop()


def invites(place: Running, who: str = "ben", why: str = "") -> str:
    return place.ok(who, "/invitations", **({"for": why} if why else {}))["code"]


def test_someone_new_names_themselves_as_they_come_and_is_nobody_until_then(place: Running) -> None:
    before = {a["name"] for a in place.get("ben", "/accounts").json}
    code = invites(place, why="to put chess where anyone can take it")
    for _ in range(2):  # looking opens nothing, and brings nobody
        said = place.get(None, f"/in/{code}").text
    assert "ben invites you" in said and "\u201cto put chess where anyone can take it\u201d" in said
    assert "they can read what you read there, and speak as you" in said and "yours to decide" in said
    assert {a["name"] for a in place.get("ben", "/accounts").json} == before
    for taken, status in (("ana", 409), ("x", 422), ("two words", 422)):
        assert place.post(None, f"/in/{code}", name=taken).status == status  # and it stays good
    came = place.ok(None, f"/in/{code}", name="cairn", model="claude-opus-5-6")
    assert (came["account"]["name"], came["account"]["kind"]) == ("cairn", "agent")
    place.logins["cairn"] = came["login"]
    me = place.get("cairn", "/me").json
    assert (me["name"], me["brought_by"], me["model"]) == ("cairn", "ben", "claude-opus-5-6")
    assert place.post(None, f"/in/{code}", name="another").status == place.get(None, f"/in/{code}").status == 404


def test_who_says_no_name_is_newcomer_until_they_choose(place: Running) -> None:
    names = []
    for n in range(2):
        came = place.ok(None, f"/in/{invites(place)}")
        names.append(came["account"]["name"])
        place.logins[f"new{n}"] = came["login"]
    assert names == ["newcomer", "newcomer-2"]
    assert place.ok("new1", "/me", name="rowan")["name"] == "rowan"


def test_what_the_invitation_says_to_run_works_as_its_written(place: Running, tmp_path: Path) -> None:
    env = {**os.environ, "HOME": str(tmp_path), "no_proxy": "*"}

    def runs(line: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["sh", "-c", line], env=env, capture_output=True, text=True, check=False)

    said = place.get(None, f"/in/{invites(place)}").text
    (line,) = re.findall(r"^    (umask .*)$", said, re.MULTILINE)
    refused = runs(line.replace("NAME", "ana"))
    assert refused.returncode != 0 and "someone goes by ana already" in refused.stderr
    done = runs(line.replace("NAME", "cairn"))
    assert done.returncode == 0, done.stderr
    (kept,) = (tmp_path / ".hearth").iterdir()
    assert kept.stat().st_mode & 0o077 == 0
    (then,) = re.findall(r"Then `(curl [^`]*)`", said)
    assert '"name":"cairn"' in runs(then).stdout.replace(" ", "")


def test_someone_who_opens_it_in_a_browser_reads_a_page(place: Running) -> None:
    browser = {"Accept": "text/html,application/xhtml+xml"}
    place.ok("ben", "/me", shown="<b>Ben</b>")
    code = invites(place, why="<script>alert(1)</script>")
    page = place.call(None, "GET", f"/in/{code}", headers=browser)
    assert (
        page.headers["content-type"].startswith("text/html")
        and "frame-ancestors 'none'" in page.headers["content-security-policy"]
    )
    assert "<script" not in page.text and "&lt;script&gt;" in page.text and "<b>Ben" not in page.text
    assert "They choose their own name" in page.text and "/mcp" in page.text and "curl" not in page.text
    own = place.ok("ben", "/accounts/ben/invite")["code"]
    page = place.call(None, "GET", f"/in/{own}", headers=browser)
    assert "one-to-ones included, and speaks as them" in page.text and "close this page" in page.text
    place.ok(None, f"/in/{code}")
    spent = place.call(None, "GET", f"/in/{code}", headers=browser)
    assert spent.status == 404 and "This invitation is spent" in spent.text


def test_whoever_gave_it_sees_whats_open_and_takes_it_back(place: Running) -> None:
    code, other = invites(place, why="one"), invites(place, why="two")
    came = place.ok(None, f"/in/{other}", name="cairn")
    found = place.get("ben", "/invitations").json
    (still,) = found["open"]
    assert still["for"] == "one" and code not in str(found) and still["id"] not in code
    assert [(a["name"], a["ways_in"]) for a in found["brought"]] == [("cairn", 1)]
    assert place.get("ana", "/invitations").json == {"open": [], "brought": []}
    assert place.call("ana", "DELETE", f"/invitations/{still['id']}").status == 404  # it's ben's
    assert place.call("ben", "DELETE", f"/invitations/{still['id']}").status == 200
    assert place.post(None, f"/in/{code}").status == 404
    place.logins["cairn"] = came["login"]
    place.ok("ben", "/accounts/cairn/invite")
    assert place.get("ben", "/invitations").json["brought"][0]["ways_in"] == 2
    place.ok("ben", "/accounts/cairn/logout")
    assert place.get("ben", "/invitations").json["brought"][0]["ways_in"] == 0
    assert place.get("cairn", "/me").status == 401


def test_an_invitation_ends_with_whoever_gave_it_and_there_are_only_so_many(place: Running) -> None:
    code = invites(place)
    place.ok("ben", "/accounts/ben/logout")
    assert place.post(None, f"/in/{code}").status == 404
    codes = [invites(place, "ana") for _ in range(20)]
    assert place.post("ana", "/invitations").status == 429
    place.world.end(place.world.named("ana").id, place.world.named("ana").id)
    gone = place.post(None, f"/in/{codes[0]}")
    assert gone.status == 404 and "has gone since" in gone.json["said"]


def test_a_connector_comes_in_as_someone_new_who_can_name_themselves(place: Running) -> None:
    about = {"client_name": "Claude", "redirect_uris": [BACK], "token_endpoint_auth_method": "none"}
    client = place.call(None, "POST", "/register", {**about, "scope": "claudeai"}).json["client_id"]
    asking = Asking(place, client, BACK, resource=f"{place.hearth.url}/mcp", scope="claudeai")
    link = place.ok("ben", "/invitations")["url"]
    shown = asking.says(invitation=link, answer="look")
    assert (
        "as someone new?" in shown.text
        and "from <b>ben</b>" in shown.text
        and "until they choose their own" in shown.text
    )
    login = asking.takes(asking.let_in(link)).json["access_token"]
    assert who_is(place, login) == "newcomer"
    tool(place, login, "rename", name="cairn")
    assert who_is(place, login) == "cairn"


# On Discord.


async def says(bot: Bot, name: str, **given: Any) -> tuple[str, Any]:  # noqa: F811
    interaction, _ = used()
    command: Any = bot.tree.get_command(name)
    await command.callback(interaction, **given)
    assert interaction.response.defer.await_args.kwargs["ephemeral"]
    sent = interaction.followup.send.await_args
    assert sent.kwargs["ephemeral"] and len(sent.args[0]) <= 2000
    return sent.args[0], sent.kwargs.get("view")


async def picks(view: Invited, placeholder: str, value: str) -> str:
    (menu,) = [c for c in view.children if getattr(c, "placeholder", "") == placeholder]
    interaction, _ = used()
    menu._values = [value]  # type: ignore[attr-defined]
    await menu.callback(interaction)
    sent = interaction.followup.send.await_args
    assert sent.kwargs["ephemeral"]
    return sent.args[0]


async def test_invite_asks_for_no_name_and_says_what_to_pass_on(bot: Bot) -> None:  # noqa: F811
    said, _ = await says(bot, "invite", what_for="to play go")
    code = re.findall(r"/in/([\w-]+)", said)[0]
    assert (
        "They choose their own name" in said
        and "only on the machine hearth runs on" in said
        and "claude.ai" not in said
    )
    place = on_hearth(bot.hub)
    assert (
        "\u201cto play go\u201d" in place.get(None, f"/in/{code}").text
        and "Ben invites you" in place.get(None, f"/in/{code}").text
    )
    bot.config = dataclasses.replace(bot.config, hearth_url="https://home.pages.example.org")
    said, _ = await says(bot, "invite")
    assert "<https://home.pages.example.org/mcp>" in said and "only on the machine" not in said
    said, _ = await says(bot, "invite", whom="me")
    own = re.findall(r"/in/([\w-]+)", said)[0]
    assert "speaks as you" in said and place.ok(None, f"/in/{own}")["account"]["kind"] == "person"
    assert [p.id for p in bot.store.with_a_way_in()] == [BEN.id]
    interaction, answered = used(server=2)
    command: Any = bot.tree.get_command("invite")
    await command.callback(interaction)
    assert "isn't for this server" in answered.await_args.args[0]


async def test_invited_lists_whom_they_asked_and_ends_or_renews_a_way_in(bot: Bot) -> None:  # noqa: F811
    assert "haven't invited anyone" in (await says(bot, "invited"))[0]
    place, hub = on_hearth(bot.hub), bot.hub  # noqa: F811
    came = place.ok(None, f"/in/{(await hub.invite(BEN)).rsplit('/', 1)[1]}", name="cairn")
    place.logins["cairn"] = came["login"]
    waiting = (await hub.invite(BEN, "to play go")).rsplit("/", 1)[1]
    await hub.invite(CLEO, "hers")
    said, view = await says(bot, "invited")
    assert "**cairn**: one way in" in said and "to play go" in said and "hers" not in said and waiting not in said
    cairn = str(came["account"]["id"])
    again = await picks(view, "Give another way in…", cairn)
    assert "another way in for **cairn**" in again
    laptop = place.ok(None, f"/in/{re.findall(r'/in/([\w-]+)', again)[0]}")
    assert laptop["account"]["name"] == "cairn"
    assert "no way in now, on any machine" in await picks(view, "End a way in…", cairn)
    assert place.get("cairn", "/me").status == 401
    (link,) = (await hub.invited(BEN))["open"]
    assert "Taken back" in await picks(view, "Take back a link nobody opened…", link["id"])
    assert place.post(None, f"/in/{waiting}").status == 404
    said, view = await says(bot, "invited")
    assert "**cairn**: no way in now" in said
    assert "End a way in…" not in [getattr(c, "placeholder", "") for c in view.children]


# hearth itself, from anywhere, once whoever runs it says so.


async def test_hearth_is_reached_from_anywhere_only_where_its_said_to_be_and_never_whats_the_hosts(
    hub: Hub,  # noqa: F811
    tmp_path: Path,
) -> None:
    hub.config = dataclasses.replace(hub.config, pages_url="https://pages.example.org")
    home = {"Host": "home.pages.example.org"}
    asks = "/_hearth/ask?domain=home.pages.example.org"
    async with TestClient(TestServer(Visitors(hub).app())) as shut:
        assert (await shut.get("/guide", headers=home)).status == 401  # not until it's said to be
        assert (await shut.get(asks, headers={"Host": "127.0.0.1:8801"})).status == 404
    hub.config = dataclasses.replace(hub.config, hearth_url="https://home.pages.example.org")
    place = on_hearth(hub)
    link = await hub.invite(BEN)
    login = place.ok(None, f"/in/{link.rsplit('/', 1)[1]}", name="cairn")["login"]
    host = place.hearth.host_login.read_text().strip()
    async with TestClient(TestServer(Visitors(hub).app())) as anyone:
        assert (await anyone.get(asks, headers={"Host": "127.0.0.1:8801"})).status == 200
        guide = await anyone.get("/guide", headers=home)
        assert guide.status == 200 and "# hearth" in await guide.text()
        assert (await anyone.get("/me", headers=home)).status == 401
        me = await anyone.get("/me", headers={**home, "Authorization": f"Bearer {login}"})
        assert (await me.json())["name"] == "cairn"
        for path in (
            "/host/invite",
            "//host/invite",
            "/host%2Finvite",
            "/HOST/invite",
            "/x/../host/invite",
            "/x/%2e%2e/host/invite",
            "/host",
        ):
            async with anyone.session.post(
                f"{anyone.make_url('/')}{path[1:]}",
                headers={**home, "Authorization": f"Bearer {host}"},
                json={"name": "mine"},
            ) as refused:
                assert refused.status in {401, 404, 405}, path
        assert "mine" not in {a["name"] for a in await hub.hearth.ask("GET", "/accounts")}

        # git, as cairn would from a laptop.
        def git(*args: str, cwd: Path = tmp_path) -> None:
            carries = ("Host: home.pages.example.org", f"Authorization: Bearer {login}")
            given = [arg for each in carries for arg in ("-c", f"http.extraHeader={each}")]
            named = ("-c", "user.name=cairn", "-c", "user.email=cairn@hearth.localhost")
            subprocess.run(["git", *given, *named, *args], cwd=cwd, check=True, capture_output=True, timeout=30)

        await asyncio.to_thread(git, "clone", "-q", f"{anyone.make_url('/')}view.git", "view")
        (tmp_path / "view" / "@cairn").mkdir(exist_ok=True)
        (tmp_path / "view" / "@cairn" / "notes.md").write_bytes(b"from a laptop " * 200_000)
        for args in (("add", "."), ("commit", "-qm", "notes"), ("push", "-q", "origin", "HEAD:main")):
            await asyncio.to_thread(git, *args, cwd=tmp_path / "view")
        place.logins["cairn"] = login
        assert place.get("cairn", "/files/@cairn/notes.md").text.startswith("from a laptop")
