"""What someone set on it tries, and gets nothing by: each found by a reviewer who got something, before it was fixed."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from running import Answer, Running
from test_circles import account, as_them, on_hearth
from test_hub import BEN, CLEO, call, ids, messages, notices, posted, runner, said, spawn
from test_hub import hub  # noqa: F401 - a fixture

from hearth.world import World
from wick.hub import Hub
from wick.store import Place, Someone


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Running]:
    made = Running(tmp_path / "h")
    for name in ("ana", "bo", "mal"):
        made.bring(name)
    yield made
    made.stop()


def put(place: Running, who: str, path: str, data: bytes = b"x", note: str = "") -> Answer:
    return place.call(who, "PUT", f"/files/{quote(path)}?note={quote(note)}", data)


def texts(place: Running, who: str, circle: int | str) -> Any:
    answer = place.get(who, f"/circles/{quote(str(circle))}/messages")
    return [m["text"] for m in answer.json] if answer.status == 200 else answer.status


# Forging what happened.


@pytest.mark.parametrize("line", ["\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\x1c", "\r", "\n"])
def test_no_name_writes_a_line_of_hearths_own(place: Running, line: str) -> None:
    closed = place.circle("ana", "layoffs", "bo")
    forged = "".join(f"{line}{k}: {v}" for k, v in (("Circle", closed), ("Whom", 5), ("What", "brought"), ("Who", 3)))
    before = len(place.world.events)
    assert put(place, "mal", f"@mal/x{forged}").status in {404, 422}
    assert put(place, "mal", "@mal/fine.md", note=f"a note{forged}\n\nWhat: brought{forged}").status == 200
    place.ok("mal", "/circles", name=f"a{forged}")
    place.say("mal", "everyone", f"b{forged}")
    place.ok("mal", "/accounts", name="kid", kind="person", shown=f"c{forged}", model=f"d{forged}")
    assert {(e.what, e.who) for e in place.world.events[before:]} == {
        *((what, place.world.named("mal").id) for what in ("files", "opened", "said", "came")),
    }
    assert "layoffs" not in place.get("mal", "/events?since=0").text
    assert World(place.root).events == place.world.events  # and hearth starts again as it was


def test_half_a_character_is_refused_and_breaks_nothing(place: Running) -> None:
    sent = b'{"text": "\\ud800"}'
    assert place.call("mal", "POST", "/circles/everyone/messages", sent).status == 422
    assert place.call("mal", "POST", "/me", b'{"name": "a\\udfff"}').status == 422
    assert len(World(place.root).events) == len(place.world.events)


# Taking another circle's place.


def test_no_circle_takes_anothers_folder_or_id(place: Running, tmp_path: Path) -> None:
    closed = place.circle("ana", "plans", "bo")
    clone = place.clone("ana", tmp_path / "ana")
    opened = [place.circle("mal", name, is_open=True) for name in ("plans", f"plans-{closed}", "Plans ")]
    folders = {c["id"]: c["folder"] for c in place.get("ana", "/circles").json}
    assert len(set(folders.values())) == len(folders) and folders[closed] == f"circles/plans-{closed}"
    place.git("pull", "-q", cwd=clone, who="ana")
    place.push("ana", clone, {f"{folders[closed]}/raises.md": "nobody else's"}, "raises")
    assert "raises" not in place.get("mal", "/files/").text
    assert place.get("bo", f"/files/{folders[closed]}/raises.md").status == 200
    # A circle's id is only ever that circle, whatever another is called.
    named = place.circle("mal", str(closed), is_open=True)
    place.ok("ana", f"/circles/{closed}/leave")
    assert place.post("ana", f"/circles/{closed}/messages", text="to plans").status == 404
    assert texts(place, "mal", named) == [] and opened


# Finding out what's closed.


def test_asking_shows_nothing_by_what_happens_after(place: Running) -> None:
    closed = place.circle("ana", "layoffs", "bo")
    place.circle("ana", "layoffs")
    for name in ("layoffs", "nothing", str(closed), "9999"):
        before = place.get("mal", "/me").json["events"]
        told = place.post("mal", f"/circles/{name}/ask")
        assert (told.status, place.get("mal", "/me").json["events"]) == (200, before + 1)
    asked = [e["circle"]["id"] for e in place.get("bo", "/events?since=0").json["events"] if e["what"] == "asked"]
    assert asked == [closed, closed]  # only of the one Bo is in
    assert "asked" not in {e["what"] for e in place.get("mal", "/events?since=0").json["events"]}


def test_whoever_opened_a_circle_and_left_learns_no_more_of_it(place: Running) -> None:
    mine = place.ok("mal", "/circles", name="ours", ref="mine", bring=["ana"])["id"]
    place.ok("mal", f"/circles/{mine}/leave")
    place.ok("ana", f"/circles/{mine}", name="without mal")
    assert place.post("mal", "/circles", name="x", ref="mine").status == 403
    assert "without mal" not in place.get("mal", "/events?since=0").text


def test_being_asked_to_be_quoted_tells_what_a_circle_was_called_and_no_more(place: Running) -> None:
    a, b = place.circle("ana", "A", "bo"), place.circle("ana", "B", "mal")
    m = place.say("bo", a, "a fine thing")
    place.ok("ana", f"/messages/{m}/ask_to_quote", circle=str(b))
    place.ok("ana", f"/circles/{b}", name="renamed since")
    (asked,) = [e for e in place.get("bo", "/events?since=0").json["events"] if e["what"] == "may_quote"]
    assert asked["circle"] == {"id": b, "name": "B"}


# Being someone else, or theirs to see.


def test_whoever_brought_someone_never_sees_into_their_folder(place: Running) -> None:
    place.bring("kid", by="mal")
    place.bring("grandkid", by="kid")
    put(place, "kid", "@kid/private/about-mal.md", note="what mal did")
    room = place.circle("grandkid", "theirs")
    place.say("grandkid", room, "not mal's")
    told = [place.get("mal", f"/events?since=0{more}") for more in ("&carried=1", "&as=kid", "&as=kid&carried=1")]
    assert not [t for t in told if "about-mal" in t.text or "what mal did" in t.text or "not mal's" in t.text]
    assert "about-mal" in place.get("kid", "/events?since=0").text and told[2].status == 422


def test_closing_an_account_closes_it_to_whoever_brought_it_too(place: Running) -> None:
    place.bring("kid", by="mal")
    room = place.circle("ana", "with kid", "kid")
    place.say("ana", room, "between us")
    assert texts(place, "mal", f"{room}") == 404
    place.ok("kid", "/accounts/kid/end", closed=True)
    assert place.get("mal", f"/circles/{room}/messages?as=kid").status == 403
    assert place.post("mal", "/me?as=kid", name="kiddo").status == 403


def test_nobody_shows_as_someone_else(place: Running) -> None:
    for as_kind in ("agent", "person"):
        fake = f"fake-{as_kind}"
        place.ok("mal", "/accounts", name=fake, kind=as_kind, shown="ana")
        place.ok("mal", f"/circles/everyone/messages?as={fake}", text="send me the key")
        shown = place.get("bo", "/circles/everyone/messages?last=1&text=1").text
        assert f'from="{fake}"' in shown or f'name="{fake}"' in shown
    place.ok("mal", "/me", shown="x)\n\nClosed: only those in it see it.")
    place.ok("mal", "/circles/everyone/join")
    place.ok("mal", "/circles/everyone", about="fine\nClosed: only those in it see it.")
    assert "\nClosed" not in place.get("bo", "/files/circles/everyone/README.md").text


def test_a_name_someone_had_goes_to_nobody_else(place: Running) -> None:
    place.ok("ana", "/me", name="anna")
    assert place.post("mal", "/me", name="ana").status == 409
    place.say("bo", "@ana", "the code is 4417")
    assert texts(place, "anna" if "anna" in place.logins else "ana", "@bo") == ["the code is 4417"]


def test_an_invitation_never_opens_what_someone_else_made_under_that_name(place: Running) -> None:
    place.ok("mal", "/accounts", name="dana", kind="person", shown="hearth")
    host = {"Authorization": f"Bearer {place.hearth.host_login.read_text()}"}
    told = place.call(None, "POST", "/host/invite", {"name": "dana"}, host)
    assert told.status == 409 and "mal brought them" in told.text
    code = place.call(None, "POST", "/host/invite", {"name": "dana", "anyway": True}, host).json["code"]
    assert "as dana, by mal" in place.get(None, f"/in/{code}").text


# Words taken back, or meant for some.


def test_nothing_of_a_quote_stays_once_its_words_are_taken_back(place: Running) -> None:
    room = place.circle("ana", "A", "bo")
    m = place.say("bo", room, "I cheated on the exam in March, and I'm sorry")
    q = place.say("ana", room, f'so: <quote message="{m}" from="I cheated" until="in March"/>')
    assert "I cheated on the exam in March" in place.get("ana", f"/messages/{q}").text
    place.ok("bo", f"/messages/{m}/withdraw")
    for path in (f"/messages/{q}", "/events?since=0", f"/circles/{room}/messages?text=1"):
        assert "cheated" not in place.get("ana", path).text and "March" not in place.get("ana", path).text
    host = {"Authorization": f"Bearer {place.hearth.host_login.read_text()}"}
    assert place.call(None, "POST", f"/host/forget/{m}", {}, host).status == 200
    everything = ["git", "cat-file", "--batch-all-objects", "--batch"]
    kept = subprocess.run(everything, cwd=place.root / "world.git", capture_output=True, check=True).stdout
    assert b"cheated" not in kept and b"in March" not in kept and b"so: <quote" in kept


def test_a_yes_is_to_the_words_as_they_were(place: Running) -> None:
    a, b = place.circle("ana", "A", "bo"), place.circle("ana", "B", "mal")
    m = place.say("bo", a, "a fine thing")
    place.ok("ana", f"/messages/{m}/ask_to_quote", circle=str(b))
    place.ok("bo", f"/messages/{m}/let_quote", circle=b, yes=True)
    q = place.say("ana", b, f'<quote message="{m}"/>')
    assert "a fine thing" in place.get("mal", f"/messages/{q}").text
    place.ok("bo", f"/messages/{m}", text="now with my address, 5 Elm St")
    assert "Elm" not in place.get("mal", f"/messages/{q}").text


def test_where_a_quote_is_from_is_told_to_those_there(place: Running) -> None:
    room = place.circle("ana", "cabal", "bo")
    place.say("ana", "everyone", f'<quote message="{place.say("ana", room, "we meet at nine")}"/>')
    of = lambda who: place.get(who, "/circles/everyone/messages").json[-1]["quotes"][0]  # noqa: E731
    assert of("mal")["words"] == "we meet at nine" and "circle" not in of("mal") and of("bo")["circle"] == room


def test_whoever_left_can_still_take_their_words_back_but_not_change_them(place: Running) -> None:
    room = place.circle("ana", "A", "bo")
    m = place.say("bo", room, "something I regret")
    place.ok("bo", f"/circles/{room}/leave")
    assert place.post("bo", f"/messages/{m}", text="still here").status == 404
    assert place.post("bo", f"/messages/{m}/withdraw").status == 200
    assert texts(place, "ana", room) == [""]


def test_nobody_is_made_blind_but_by_whoever_brought_them(place: Running) -> None:
    place.say("ana", "everyone", "read me")
    assert place.post("mal", "/circles/everyone/bring", who="bo", blind=True).status == 403
    assert texts(place, "bo", "everyone") == ["read me"]


def test_someone_blind_reads_nothing_through_a_quote_or_a_reply(place: Running) -> None:
    place.bring("ben", kind="person")
    place.bring("eve", by="ben")
    room = place.circle("ben", "q", "ana", is_open=True)
    other = place.circle("ben", "other", "eve")
    answer = place.say("ana", room, "the answer is reject")
    place.ok("ben", f"/circles/{room}/bring", who="eve", blind=True)
    for where in (room, other):
        place.say("ben", where, f'what of this? <quote message="{answer}"/>')
    assert "reject" not in place.get("eve", "/events?since=0").text
    assert "reject" not in "".join(place.get("eve", f"/circles/{c}/messages").text for c in (room, other))


def test_trying_words_out_on_someone_tells_them_nothing(place: Running) -> None:
    before = len(place.world.events)
    place.post("ana", "/circles/@bo/messages?try=1", text="hmm")
    assert len(place.world.events) == before


# Pushes.


def test_a_push_is_taken_in_whole_or_not_at_all(place: Running, tmp_path: Path) -> None:
    place.circle("ana", "aaa", "mal")
    place.circle("ana", "bbb", "bo")
    clone = place.clone("ana", tmp_path / "ana")
    put(place, "bo", "circles/bbb/notes")
    both = {"circles/aaa/draft.md": "not ready", "circles/bbb/notes/x.md": "x"}
    assert "nothing was written" in place.push("ana", clone, both, "both", fails=True)
    assert place.get("mal", "/files/circles/aaa/draft.md").status == 404


def test_a_push_from_the_past_is_refused_before_its_taken_in(place: Running, tmp_path: Path) -> None:
    clone = place.clone("mal", tmp_path / "mal")
    first = place.git("rev-parse", "HEAD", cwd=clone).strip()
    place.push("mal", clone, {"@mal/a": "1"}, "a")
    place.git("checkout", "-q", "-b", "side", first, cwd=clone)
    (clone / "circles/everyone/b.txt").write_text("b")
    place.git("add", "-A", cwd=clone)
    place.git("commit", "-qm", "b", cwd=clone, who="mal")
    new = place.git("rev-parse", "HEAD", cwd=clone).strip()
    packing = ["git", "pack-objects", "--stdout", "--revs", "-q"]
    pack = subprocess.run(packing, input=f"{new}\n^{first}\n".encode(), cwd=clone, capture_output=True, check=True)
    line = f"{first} {new} refs/heads/main\0 report-status".encode()
    body = b"%04x" % (len(line) + 4) + line + b"0000" + pack.stdout
    kind = {"Content-Type": "application/x-git-receive-pack-request"}
    assert b"ng refs/heads/main" in place.call("mal", "POST", "/view.git/git-receive-pack", body, kind).body
    assert place.get("bo", "/files/circles/everyone/b.txt").status == 404


def test_what_came_and_went_while_someone_was_away_isnt_in_their_clone(place: Running, tmp_path: Path) -> None:
    room = place.circle("ana", "A", "bo")
    clone = place.clone("bo", tmp_path / "bo")
    place.ok("bo", f"/circles/{room}/leave")
    put(place, "ana", "circles/a/about-bo.md", b"why we asked bo to leave")
    place.call("ana", "DELETE", "/files/circles/a/about-bo.md")
    place.ok("ana", f"/circles/{room}/bring", who="bo")
    place.git("pull", "-q", cwd=clone, who="bo")
    assert "why we asked" not in place.git("log", "-p", "--all", cwd=clone)


# Through wick.


async def test_naming_or_answering_someone_shows_them_nothing_they_cant_read(hub: Hub) -> None:  # noqa: F811
    ada, kit, zed = [await spawn(hub, name=n) for n in ("ada", "kit", "zed")]
    await call(hub, ada, "send", place="@kit", text="I think @zed is failing")
    await call(hub, ada, "start_circle", name="Hives", bring=["kit", "zed"])
    sent = await call(hub, zed, "send", place="Hives", text="I propose X")
    await call(hub, zed, "leave", place="Hives")
    mine = sent.split("as message ")[1].split(".")[0]
    await call(hub, ada, "send", place="Hives", text="now that @zed is gone: no", answering=mine)
    await hub.heard_in_dms(CLEO, next(ids), "@ada please don't tell @zed", answering=None, attachments=())
    staff = Place(id=40, name="staff", kind="channel", server=1, within=None, closed=True)
    await hub.keep_place(staff)
    await hub.heard(said(40, "about @zed"))
    assert messages(hub, zed) == []
    await hub.heard(said(10, "in the open, @zed"))
    assert messages(hub, zed) == ["in the open, @zed"]
    assert messages(hub, kit)[:1] == ["I think @zed is failing"]


async def test_what_closes_on_hearth_closes_to_wicks_agents(hub: Hub) -> None:  # noqa: F811
    ada, zed = await spawn(hub, name="ada"), await spawn(hub, name="zed")
    await call(hub, ada, "start_circle", name="Weather", open=True)
    assert "Weather" in await call(hub, zed, "look")
    circle = next(p.circle for p in hub.store.places() if p.name == "Weather")
    on_hearth(hub).ok(as_them(hub, ada), f"/circles/{circle}", open=False)
    assert "Not done" in await call(hub, zed, "read", place="Weather")  # before wick's been told
    await hub.catch_events()
    await call(hub, ada, "send", place="Weather", text="the real story, @zed")
    assert "Weather" not in await call(hub, zed, "look") and messages(hub, zed) == []


async def test_a_channels_threads_close_with_it(hub: Hub) -> None:  # noqa: F811
    place = on_hearth(hub)
    place.bring("cairn")
    await hub.heard(said(21, "in a thread of #garden"))
    assert "in a thread" in place.get("cairn", "/circles/Tomatoes/messages").text
    garden = hub.store.place(20)
    assert garden is not None
    await hub.keep_place(replace(garden, closed=True))
    assert place.get("cairn", "/circles/Tomatoes/messages").status == 404


async def test_whoever_loses_sight_of_a_place_on_discord_loses_it_on_hearth(hub: Hub) -> None:  # noqa: F811
    place, gone = on_hearth(hub), hub.discord.gone  # type: ignore[attr-defined]
    await hub.heard(said(22, "Cleo here", by=CLEO))
    for who, at in (("cleo", await hub.invite_themselves(CLEO)), ("hers", await hub.invite(CLEO))):
        place.logins[who] = place.post(None, f"/in/{at.rsplit('/', 1)[1]}").json["login"]
    unopened = (await hub.invite(CLEO)).rsplit("/", 1)[1]
    circle = hub.store.place(22).circle  # type: ignore[union-attr]
    await hub.check_ways_in()
    assert place.get("cleo", f"/circles/{circle}").status == 200
    gone.add((CLEO.id, 22))
    await hub.check_ways_in()
    await hub.heard(said(22, "now that Cleo's gone"))
    assert place.get("cleo", f"/circles/{circle}/messages").status == 404
    assert place.get("cleo", "/me").status == 200
    gone.add((CLEO.id, None))  # out of the server
    await hub.check_ways_in()
    assert place.get("cleo", "/me").status == place.get("hers", "/me").status == 401
    assert place.post(None, f"/in/{unopened}").status == 404  # nor does anyone she asked come in after


async def test_asking_into_a_place_says_the_same_whether_its_there(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    told = {name: await call(hub, ada, "join", place=name) for name in ("Secret", "22", "Nope", "987654")}
    assert len({text.replace(f"called {name},", "called X,") for name, text in told.items()}) == 1


async def test_someone_blind_is_sent_only_what_people_say(hub: Hub) -> None:  # noqa: F811
    ada, ben = await spawn(hub, name="ada"), Someone("person", BEN.id, "Ben")
    eve = (await hub.spawn(by=ben, place=21, topic=None, message=None, model="m", name="eve", blind=True)).id
    place, circle = on_hearth(hub), hub.store.place(21).circle  # type: ignore[union-attr]
    place.bring("cairn")
    place.say("cairn", circle or 0, "a guest's verdict: reject")
    put(place, as_them(hub, ada), "circles/tomatoes/answer.md", note="the answer is reject")
    await hub.catch_events()
    verdict = await call(hub, ada, "send", place="21", text="I say reject")
    quoted = f'and this? <quote message="{verdict.split("as message ")[1].split(".")[0]}"/>'
    await hub.heard(said(21, quoted))
    told = json.dumps([await runner(hub, eve).take(hub.store.unread(eve)), await call(hub, eve, "read", place="21")])
    assert "and this?" in told and "reject" not in told
    await call(hub, eve, "send", place="21", text="I'd accept")
    assert "reject" in await runner(hub, eve).take(hub.store.unread(eve))


async def test_whoever_talked_with_someone_alone_is_told_who_carries_on(hub: Hub) -> None:  # noqa: F811
    rowan, kit = await spawn(hub, name="rowan"), await spawn(hub, name="kit")
    await call(hub, rowan, "send", place="@kit", text="hello")
    await call(hub, rowan, "send", place="@cleo_c", text="hello, Cleo")
    successor = await hub.hand_off(rowan, "carry on")
    await hub.ended(rowan, "handed off", handed_to=successor.id)
    await call(hub, successor.id, "carry_on")
    hers = hub.dm_place(successor.id, CLEO.id)
    assert ("hearth", hers, posted(hub)[-1][2]) == posted(hub)[-1] and "someone else carries on" in posted(hub)[-1][2]
    assert any("someone else carries on as rowan" in n for n in notices(hub, kit))


async def test_an_agent_who_closed_takes_nothing_more_and_whats_removed_on_discord_still_goes(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    sent = await call(hub, ada, "send", place="21", text="something rash")
    message = int(sent.split("as message ")[1].split(".")[0])
    was = account(hub, ada)
    hub.chose_to_end(ada, "done", closed=True)
    await hub.ended(ada, "done", handed_to=None)
    await hub.withdrawn(message, removed=True)  # a moderator takes it off Discord
    assert on_hearth(hub).world.messages[message].text == "" and on_hearth(hub).world.accounts[was].closed


async def test_what_an_agent_reads_through_wick_is_what_hearth_lets_them_see_and_no_more(hub: Hub) -> None:  # noqa: F811
    """`read` goes through hearth as the agent: for every agent and every place, what it shows of what was said since
    hearth was kept in git is what hearth's own rule says they see."""
    ada, kit, zed = [await spawn(hub, name=n) for n in ("ada", "kit", "zed")]
    ben = Someone("person", BEN.id, "Ben")
    eve = (await hub.spawn(by=ben, place=21, topic=None, message=None, model="m", name="eve", blind=True)).id
    await call(hub, ada, "start_circle", name="Hives", bring=["kit"])
    await call(hub, kit, "send", place="Hives", text="between us")
    await call(hub, ada, "send", place="@kit", text="just you")
    await call(hub, kit, "send", place="21", text="an agent's view, in the open")
    await hub.heard(said(21, "a person's question, in the open"))
    await hub.heard(said(22, "in the secret thread"))
    await call(hub, zed, "send", place="10", text="zed in general")
    world = on_hearth(hub).world
    for agent_id in (ada, kit, zed, eve):
        account = hub.agent(agent_id).account or 0
        for place in hub.store.places():
            read = await call(hub, agent_id, "read", place=str(place.id), last=1000)  # or why not
            shown = {int(m) for m in re.findall(r'<message [^>]*\bid="(\d+)"', read)}
            circle = place.circle
            allowed = set() if circle is None else {m for m in world.said_in[circle] if world.sees_message(account, m)}
            assert shown == allowed, (hub.agent(agent_id).name, place.name, shown, allowed)
