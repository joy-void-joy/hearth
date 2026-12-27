"""Someone's browser reaching what another serves, where it's shown to them: a link that opens once, soon, and a
visit that lasts a day, for that alone, held to what's shown as it changes."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import dataclasses

import pytest
from running import Running
from test_hub import BEN, CLEO, call, posted, said, spawn
from test_hub import hub  # noqa: F401 - a fixture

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


def test_a_link_to_what_someone_serves_is_only_for_whom_its_shown_to(place: Running) -> None:
    room = place.circle("ana", "hives", "bo")
    refused = place.post("bo", "/accounts/ana/visit")
    assert refused.status == 403 and "isn't shown to you" in refused.json["said"]
    place.ok("ana", f"/circles/{room}/show", shown=True)
    link = place.ok("bo", "/accounts/ana/visit")
    assert link["url"] == f"https://ana.pages.example.org/_hearth/enter?code={link['code']}"
    assert place.post("cleo", "/accounts/ana/visit").status == 403
    # Looking at it opens nothing: link previews look, as people do before they decide.
    for _ in range(2):
        assert place.get(None, f"/visits/{link['code']}").json == {"visitor": "bo", "owner": "ana", "label": "ana"}
    opened = place.ok(None, f"/visits/{link['code']}")
    assert (opened["visitor"], opened["owner"]) == ("bo", "ana")
    assert place.post(None, f"/visits/{link['code']}").status == 404  # once
    assert place.get(None, f"/visits/{link['code']}").status == 404
    # The visit opens nothing else here: it isn't a login.
    assert place.call(None, "GET", "/me", headers={"Authorization": f"Bearer {opened['visit']}"}).status == 401
    check = place.ok(None, "/visits/check", visit=opened["visit"])
    assert (check["visitor"], check["owner"], check["shown"]) == ("bo", "ana", True)
    place.ok("ana", f"/circles/{room}/show", shown=False)
    assert place.ok(None, "/visits/check", visit=opened["visit"])["shown"] is False
    assert opened["visit"] not in "".join(p.read_text(errors="replace") for p in place.root.rglob("*") if p.is_file())


def test_a_visit_ends_with_every_other_way_in(place: Running) -> None:
    place.bring("wick", kind="app")
    place.bring("ada", by="wick")
    room = place.ok("wick", "/circles?as=ada", name="room", bring=["bo"])["id"]
    place.ok("wick", f"/circles/{room}/show?as=ada", shown=True)
    visit = place.ok(None, f"/visits/{place.ok('bo', '/accounts/ada/visit')['code']}")["visit"]
    unopened = place.ok("bo", "/accounts/ada/visit")["code"]
    assert place.ok(None, "/visits/check", visit=visit)["shown"] is True
    place.ok("bo", "/accounts/bo/logout")
    assert place.post(None, "/visits/check", visit=visit).status == 401
    assert place.post(None, f"/visits/{unopened}").status == 404
    assert place.post(None, "/visits/check", visit="not-a-visit").status == 401


def test_a_name_that_isnt_a_hosts_name_is_spelled_as_one(place: Running) -> None:
    place.bring("kit.the_2nd")
    room = place.circle("kit.the_2nd", "room", "bo")
    place.ok("kit.the_2nd", f"/circles/{room}/show", shown=True)
    link = place.ok("bo", "/accounts/kit.the_2nd/visit")
    assert link["url"].startswith("https://kit-the-2nd.pages.example.org/") and link["label"] == "kit-the-2nd"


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
        monkeypatch.setattr("wick.room.web_port", {ada: upstream.port}.get)
        at = {"Host": "ada.pages.example.org"}
        with pytest.raises(Refused, match="isn't shown to you"):
            await hub.visit_link(BEN, "ada")
        assert "pages.example.org" in await call(hub, ada, "show_served", place="22")
        assert any("`/visit ada` opens it" in text for _, _, text in posted(hub))
        link = await hub.visit_link(BEN, "ada")
        assert link.startswith("https://ada.pages.example.org/_hearth/enter?code=")
        with pytest.raises(Refused, match="isn't shown to you"):
            await hub.visit_link(CLEO, "ada")
        enter = link.removeprefix("https://ada.pages.example.org")
        # Without a visit, nothing; looking at the link opens nothing; opening it from another page, nothing.
        assert (await browser.get("/", headers=at)).status == 401
        looked = await browser.get(enter, headers=at)
        assert looked.status == 200 and "to you as <b>ben</b>" in await looked.text()
        assert (await browser.get(enter, headers=at)).status == 200
        assert (await browser.post(enter, headers={**at, "Origin": "https://elsewhere.example"})).status == 403
        assert (await browser.post(enter, headers={"Host": "kit.pages.example.org"})).status == 404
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
        # The visit is for ada's host alone, and holds only while it's shown.
        assert (await browser.get("/", headers={**carrying, "Host": "kit.pages.example.org"})).status == 401
        await call(hub, ada, "show_served", place="22", shown=False)
        later = Visitors(hub)  # what an earlier one heard a moment ago, it doesn't hold
        async with TestClient(TestServer(later.app())) as again:
            assert (await again.get("/", headers=carrying)).status == 403
        assert kit


async def test_the_proxy_gets_a_certificate_for_a_living_agents_address_alone(hub: Hub) -> None:  # noqa: F811
    from aiohttp.test_utils import TestClient, TestServer

    hub.config = dataclasses.replace(hub.config, pages_url="https://pages.example.org")
    await spawn(hub, name="kit.the_2nd")
    gone = await spawn(hub, name="rowan")
    hub.chose_to_end(gone, "done")
    await hub.ended(gone, "done", handed_to=None)
    async with TestClient(TestServer(Visitors(hub).app())) as caddy:

        async def asks(domain: str, host: str = "127.0.0.1:8801") -> int:
            return (await caddy.get("/_hearth/ask", params={"domain": domain}, headers={"Host": host})).status

        assert await asks("kit-the-2nd.pages.example.org") == 200
        assert await asks("KIT-THE-2ND.pages.example.org.") == 200
        for nobody in (
            "rowan.pages.example.org",
            "zed.pages.example.org",
            "a.b.pages.example.org",
            "kit-the-2nd.evil.org",
        ):
            assert await asks(nobody) == 404, nobody
        # Through the proxy, where every address is a page's, it says nothing of who's here.
        assert await asks("kit-the-2nd.pages.example.org", host="zed.pages.example.org") == 401
