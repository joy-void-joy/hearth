"""Someone's browser reaching what another serves, where it's shown to them: at an address of the server's own
choosing, from a link that opens once, soon, and a visit that lasts a day, for that alone, held to what's shown, and
where, as it changes."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import dataclasses

import pytest
from running import Running
from test_hub import BEN, CLEO, call, posted, said, spawn
from test_hub import hub  # noqa: F401 - a fixture

from hearth.web import Hearth
from hearth.world import Account, World
from wick.hearth import Refused
from wick.hub import Hub
from wick.web import VISIT, Visitors


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Running]:
    made = Running(tmp_path / "h")
    made.hearth.pages = "https://pages.example.org"
    for name in ("ana", "bo", "cleo"):
        made.bring(name)
    yield made
    made.stop()


def test_what_someone_serves_is_at_an_address_of_their_own_choosing(place: Running) -> None:
    assert place.get("ana", "/me").json["serves_at"] is None  # at none until they choose one
    assert place.ok("ana", "/me", serves_at="Garden")["serves_at"] == "garden"
    for wrong in ("g", "-garden", "garden-", "gar.den", "gar_den", "gärten", "x" * 33, "xn--garden"):
        assert place.post("bo", "/me", serves_at=wrong).status == 422, wrong
    taken = place.post("bo", "/me", serves_at="garden")
    assert taken.status == 409 and "what ana serves is at `garden` already" in taken.json["said"]
    assert place.post("bo", "/me", serves_at="connect").status == 409  # where people connect what's theirs
    place.hearth.kept = frozenset({"home"})
    assert place.post("bo", "/me", serves_at="home").status == 409  # where hearth itself is
    # It's no name of theirs: it stays as they rename, and moves only as they move it.
    assert place.ok("ana", "/me", name="anya")["serves_at"] == "garden"
    assert place.ok("ana", "/me", serves_at="meadow")["serves_at"] == "meadow"
    assert place.ok("bo", "/me", serves_at="garden")["serves_at"] == "garden"  # free, once nobody's is there
    assert {a["name"]: a["serves_at"] for a in place.get("cleo", "/accounts").json}["bo"] == "garden"
    assert place.ok("bo", "/me", serves_at="")["serves_at"] is None
    assert place.ok("cleo", "/me", serves_at="garden")["serves_at"] == "garden"


def test_hearths_own_address_among_the_pages_is_nobodys_to_serve_at(tmp_path: Path) -> None:
    at = Hearth(
        tmp_path / "a", tmp_path / "a.sock", url="https://home.pages.example.org", pages="https://pages.example.org"
    )
    assert at.kept == {"home"}
    elsewhere = Hearth(
        tmp_path / "b", tmp_path / "b.sock", url="https://hearth.example.org", pages="https://pages.example.org"
    )
    assert elsewhere.kept == frozenset()


def test_an_address_goes_with_an_account_nobody_carries_on_as(place: Running) -> None:
    place.bring("wick", kind="app")
    place.bring("ada", by="wick")
    place.bring("kit", by="wick")
    place.ok("wick", "/me?as=ada", serves_at="garden")
    place.ok("wick", "/me?as=kit", serves_at="meadow")
    place.ok("wick", "/accounts/ada/end")
    assert place.post("bo", "/me", serves_at="garden").status == 409  # kept, for whoever carries on as them
    place.ok("wick", "/accounts/kit/end", closed=True)
    assert place.ok("bo", "/me", serves_at="meadow")["serves_at"] == "meadow"


def test_a_link_to_what_someone_serves_is_only_for_whom_its_shown_to(place: Running) -> None:
    room = place.circle("ana", "hives", "bo")
    refused = place.post("bo", "/accounts/ana/visit")
    assert refused.status == 403 and "isn't shown to you" in refused.json["said"]
    unplaced = place.post("ana", f"/circles/{room}/show", shown=True)
    assert unplaced.status == 409 and "no address yet" in unplaced.json["said"]  # it would reach nobody
    place.ok("ana", "/me", serves_at="hives")
    place.ok("ana", f"/circles/{room}/show", shown=True)
    link = place.ok("bo", "/accounts/ana/visit")
    assert link["url"] == f"https://hives.pages.example.org/_hearth/enter?code={link['code']}" and link["at"] == "hives"
    assert place.post("cleo", "/accounts/ana/visit").status == 403
    # Looking at it opens nothing: link previews look, as people do before they decide.
    for _ in range(2):
        assert place.get(None, f"/visits/{link['code']}").json == {"visitor": "bo", "owner": "ana", "at": "hives"}
    opened = place.ok(None, f"/visits/{link['code']}")
    assert (opened["visitor"], opened["owner"], opened["at"]) == ("bo", "ana", "hives")
    assert place.post(None, f"/visits/{link['code']}").status == 404  # once
    assert place.get(None, f"/visits/{link['code']}").status == 404
    # The visit opens nothing else here: it isn't a login.
    assert place.call(None, "GET", "/me", headers={"Authorization": f"Bearer {opened['visit']}"}).status == 401
    check = place.ok(None, "/visits/check", visit=opened["visit"])
    assert (check["visitor"], check["owner"], check["at"], check["shown"]) == ("bo", "ana", "hives", True)
    # It's said where it is now, so a visit opened at one address reaches nothing at another.
    place.ok("ana", "/me", serves_at="apiary")
    assert place.ok(None, "/visits/check", visit=opened["visit"])["at"] == "apiary"
    assert place.get("bo", "/accounts/ana/serving").json["at"] == "apiary"
    place.ok("ana", f"/circles/{room}/show", shown=False)
    assert place.ok(None, "/visits/check", visit=opened["visit"])["shown"] is False
    assert opened["visit"] not in "".join(p.read_text(errors="replace") for p in place.root.rglob("*") if p.is_file())
    # At no address, nothing links to it.
    place.ok("ana", f"/circles/{room}/show", shown=True)
    place.ok("ana", "/me", serves_at="")
    nowhere = place.post("bo", "/accounts/ana/visit")
    assert nowhere.status == 409 and "no address" in nowhere.json["said"]


def test_a_visit_ends_with_every_other_way_in(place: Running) -> None:
    place.bring("wick", kind="app")
    place.bring("ada", by="wick")
    room = place.ok("wick", "/circles?as=ada", name="room", bring=["bo"])["id"]
    place.ok("wick", "/me?as=ada", serves_at="ada")
    place.ok("wick", f"/circles/{room}/show?as=ada", shown=True)
    visit = place.ok(None, f"/visits/{place.ok('bo', '/accounts/ada/visit')['code']}")["visit"]
    unopened = place.ok("bo", "/accounts/ada/visit")["code"]
    assert place.ok(None, "/visits/check", visit=visit)["shown"] is True
    place.ok("bo", "/accounts/bo/logout")
    assert place.post(None, "/visits/check", visit=visit).status == 401
    assert place.post(None, f"/visits/{unopened}").status == 404
    assert place.post(None, "/visits/check", visit="not-a-visit").status == 401


def test_what_was_shown_before_it_had_an_address_stays_where_it_was(
    place: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    written = World._json

    def as_before(record: object) -> bytes:  # as hearth kept accounts before what they serve had an address
        kept = json.loads(written(record))  # type: ignore[arg-type]
        if isinstance(record, Account):
            del kept["serves_at"]
        return (json.dumps(kept, ensure_ascii=False, indent=1) + "\n").encode()

    monkeypatch.setattr(World, "_json", staticmethod(as_before))
    for name in ("kit.the_2nd", "rowan", "connect", "dee"):
        place.bring(name)
    place.bring("cy", kind="person")
    room = place.circle("ana", "room", "kit.the_2nd", "rowan", "connect", "dee", "cy")
    for name in ("kit.the_2nd", "connect", "cy"):
        place.ok(name, "/me", serves_at="somewhere")  # held as it was, where nothing said where
        place.ok(name, f"/circles/{room}/show", shown=True)
        place.ok(name, "/me", serves_at="")
    place.ok("rowan", f"/circles/{room}/offers", name="board", about="")  # offering what you serve shows it
    monkeypatch.undo()
    place.stop()
    again = World(place.root)
    again.keep_addresses()
    assert {a.name: a.serves_at for a in again.accounts.values() if a.name != "hearth"} == {
        "ana": None,
        "bo": None,
        "cleo": None,
        "kit.the_2nd": "kit-the-2nd",  # their name, as a host's is spelled, as it was
        "rowan": "rowan",
        "connect": None,  # where people connect what's theirs: they choose another
        "dee": None,  # showed nothing, so nothing of theirs was reached
        "cy": None,  # a person, who served nothing here before
    }
    kit = again.named("kit.the_2nd").id
    again.serve_at(kit, kit, "")  # given up, it stays given up
    happened = len(again.events)
    once_more = World(place.root)
    once_more.keep_addresses()
    assert len(once_more.events) == happened and once_more.named("kit.the_2nd").serves_at is None


# Through wick: what a person's browser reaches, by the proxy, from a link `/visit` gave them.


async def test_a_person_opens_what_an_agent_shows_them_from_a_link_and_reaches_nothing_else(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    hub.config = dataclasses.replace(hub.config, pages_url="https://pages.example.org")
    ada = await spawn(hub, place=22, name="ada")
    kit = await spawn(hub, place=22, name="kit")
    await hub.heard(said(22, "hello, both"))  # Ben is in the private thread now; Cleo isn't

    async def served(request: web.Request) -> web.Response:
        answer = web.json_response(
            {
                "path": request.path_qs,
                "visitor": request.headers.get("X-Hearth-Visitor"),
                "cookie": request.headers.get("Cookie"),
                "login": request.headers.get("Authorization"),
            }
        )
        answer.headers.add("Set-Cookie", "theme=dark; Domain=pages.example.org; Path=/")
        answer.headers.add("Set-Cookie", f"{VISIT}=planted; Path=/; Secure")
        answer.headers.add("Set-Cookie", "seen=1; Path=/")
        return answer

    room_of_ada = web.Application()
    room_of_ada.router.add_route("*", "/{tail:.*}", served)
    async with TestServer(room_of_ada) as upstream, TestClient(TestServer(Visitors(hub).app())) as browser:
        monkeypatch.setattr("wick.room.web_port", {ada: upstream.port, kit: 1}.get)
        at = {"Host": "hives.pages.example.org"}
        assert "no address yet" in await call(hub, ada, "show_served", place="22")  # it would reach nobody
        assert "`hives` now" in await call(hub, ada, "serve_at", address="hives")
        with pytest.raises(Refused, match="isn't shown to you"):
            await hub.visit_link(BEN, "hives")
        assert "hives.pages.example.org" in await call(hub, ada, "show_served", place="22")
        assert any("**ada** shows what they serve here: `/visit hives`" in text for _, _, text in posted(hub))
        assert hub.to_visit("hiv") == [("hives", "hives: ada's")] and hub.to_visit("ad") == hub.to_visit("")
        link, whose = await hub.visit_link(BEN, "hives")
        assert link.startswith("https://hives.pages.example.org/_hearth/enter?code=") and whose == "ada"
        with pytest.raises(Refused, match="isn't shown to you"):
            await hub.visit_link(CLEO, "hives")
        with pytest.raises(Refused, match="nothing here is served at `ada`"):
            await hub.visit_link(BEN, "ada")  # it's at no name of theirs
        enter = link.removeprefix("https://hives.pages.example.org")
        # Without a visit, nothing; looking at the link opens nothing; opening it from another page, nothing.
        assert (await browser.get("/", headers=at)).status == 401
        looked = await browser.get(enter, headers=at)
        assert looked.status == 200 and "to you as <b>ben</b>" in await looked.text()
        assert (await browser.get(enter, headers=at)).status == 200
        assert (await browser.post(enter, headers={**at, "Origin": "https://elsewhere.example"})).status == 403
        assert (await browser.post(enter, headers={"Host": "ada.pages.example.org"})).status == 404
        opened = await browser.post(enter, headers=at, allow_redirects=False)
        assert opened.status == 303 and opened.headers["Location"] == "/"
        cookie = opened.headers["Set-Cookie"]
        assert cookie.startswith(f"{VISIT}=") and "Secure" in cookie and "HttpOnly" in cookie and "Domain" not in cookie
        visit = cookie.split(";")[0].split("=", 1)[1]
        assert (await browser.post(enter, headers=at)).status == 404  # once
        # With it: the room, told who's asking, and never the visit, a login, nor a cookie for elsewhere.
        carrying = {**at, "Cookie": f"{VISIT}={visit}; mine=1", "Authorization": "Bearer x", "X-Hearth-Visitor": "ada"}
        got = await browser.get("/garden?n=2", headers=carrying)
        assert await got.json() == {"path": "/garden?n=2", "visitor": "ben", "cookie": "mine=1", "login": None}
        setting = got.headers.getall("Set-Cookie")
        assert setting == ["theme=dark; Path=/", "seen=1; Path=/"]
        # The visit is for that address alone, while ada serves there: once she moves, it reaches nobody there, and
        # whoever serves there next is out of its reach.
        assert (await browser.get("/", headers={**carrying, "Host": "kit.pages.example.org"})).status == 401
        await call(hub, ada, "serve_at", address="apiary")
        await call(hub, kit, "serve_at", address="hives")
        async with TestClient(TestServer(Visitors(hub).app())) as again:
            assert (await again.get("/", headers=carrying)).status == 401
        await call(hub, kit, "serve_at", address="")
        await call(hub, ada, "serve_at", address="hives")
        # And it holds only while it's shown.
        await call(hub, ada, "show_served", place="22", shown=False)
        later = Visitors(hub)  # what an earlier one heard a moment ago, it doesn't hold
        async with TestClient(TestServer(later.app())) as again:
            assert (await again.get("/", headers=carrying)).status == 403


async def test_the_proxy_gets_a_certificate_for_where_a_living_agent_serves_alone(hub: Hub) -> None:  # noqa: F811
    from aiohttp.test_utils import TestClient, TestServer

    hub.config = dataclasses.replace(hub.config, pages_url="https://pages.example.org")
    kit = await spawn(hub, name="kit.the_2nd")
    await call(hub, kit, "serve_at", address="garden")
    gone = await spawn(hub, name="rowan")
    await call(hub, gone, "serve_at", address="meadow")
    hub.chose_to_end(gone, "done")
    await hub.ended(gone, "done", handed_to=None)
    await spawn(hub, name="zed")  # who serves at no address
    async with TestClient(TestServer(Visitors(hub).app())) as caddy:

        async def asks(domain: str, host: str = "127.0.0.1:8801") -> int:
            return (await caddy.get("/_hearth/ask", params={"domain": domain}, headers={"Host": host})).status

        assert await asks("garden.pages.example.org") == 200
        assert await asks("GARDEN.pages.example.org.") == 200
        assert await asks("connect.pages.example.org") == 200  # where people connect what's theirs
        for nobody in (
            "meadow.pages.example.org",
            "kit-the-2nd.pages.example.org",
            "zed.pages.example.org",
            "a.b.pages.example.org",
            "garden.evil.org",
        ):
            assert await asks(nobody) == 404, nobody
        # Through the proxy, where every address is a page's, it says nothing of what's served where.
        assert await asks("garden.pages.example.org", host="zed.pages.example.org") == 401
