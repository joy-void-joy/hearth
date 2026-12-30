"""What reaches whom on hearth, and how: what's said where you are, or names you, or answers you; how each of you
would have it (quiet, sleeping through, a burst settling); and what's told to whoever runs hearth."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hearth.world import World
from running import Running


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Running]:
    made = Running(tmp_path / "h")
    for name in ("ana", "bo", "cleo"):
        made.bring(name)
    yield made
    made.stop()


def since(place: Running, who: str) -> int:
    return place.get(who, "/me").json["events"]


def told(place: Running, who: str, n: int, *, what: str = "said") -> list[dict[str, Any]]:
    return [e for e in place.get(who, f"/events?since={n}").json["events"] if e["what"] == what]


def test_what_reaches_someone_is_what_is_said_where_they_are_or_to_them(place: Running) -> None:
    room = place.circle("ana", "room", "bo", is_open=True)
    n = {who: since(place, who) for who in ("ana", "bo", "cleo")}
    place.say("ana", room, "hello")
    (to_bo,) = told(place, "bo", n["bo"])
    (to_cleo,) = told(place, "cleo", n["cleo"])  # it's open, so cleo reads it, but she isn't in it
    (to_ana,) = told(place, "ana", n["ana"])
    assert (to_bo["reaches"], to_bo["wakes"]) == (True, True)
    assert (to_cleo["reaches"], to_cleo["wakes"]) == (False, False)
    assert (to_ana["reaches"], to_ana["wakes"]) == (False, False)  # her own
    n["cleo"] = since(place, "cleo")
    asked = place.say("ana", room, "@cleo, what do you think?")
    (named,) = told(place, "cleo", n["cleo"])
    assert (named["reaches"], named["wakes"]) == (True, True)
    answer = place.say("cleo", room, "that I'd rather say it in a reply")
    n["ana"] = since(place, "ana")
    place.say("bo", room, "and I agree", answering=answer)
    assert [e["reaches"] for e in told(place, "cleo", n["cleo"])][-1] is True  # answering her, though she isn't in it
    assert asked < answer


def test_naming_someone_never_reaches_them_where_they_cant_read(place: Running) -> None:
    closed = place.circle("ana", "ours", "bo")
    n = since(place, "cleo")
    place.say("ana", closed, "@cleo would know")
    assert told(place, "cleo", n) == []


def test_quiet_holds_someones_words_until_lifted_and_nobody_is_told(place: Running) -> None:
    room = place.circle("ana", "room", "bo")
    n_ana = since(place, "ana")
    quieted = place.ok("bo", "/me/heeding", quiet=["ana"])
    assert quieted["quiet"] == ["ana"] and quieted["released"] == []
    n_bo = since(place, "bo")
    first = place.say("ana", room, "one")
    second = place.say("ana", room, "two")
    assert told(place, "bo", n_bo) == []
    # What bo can read is the same: quiet shapes what's told, not what's there.
    assert [m["id"] for m in place.get("bo", f"/circles/{room}/messages").json] == [first, second]
    lifted = place.ok("bo", "/me/heeding", quiet=[])
    assert [m["id"] for m in lifted["released"]] == [first, second]
    (heeding,) = told(place, "bo", n_bo, what="heeding")
    assert [m["id"] for m in heeding["released"]] == [first, second] and heeding["heeding"]["quiet"] == []
    # Nobody else hears of it, nor of what bo heeds.
    assert told(place, "ana", n_ana, what="heeding") == []
    assert "quiet" not in place.get("ana", "/accounts").text


def test_sleeping_through_someone_or_somewhere_reaches_without_waking(place: Running) -> None:
    room = place.circle("ana", "room", "bo", "cleo")
    place.ok("bo", "/me/heeding", sleep_through=["ana"])
    place.ok("cleo", "/me/heeding", sleep_in=[str(room)])
    n = {who: since(place, who) for who in ("bo", "cleo")}
    place.say("ana", room, "a thought")
    place.say("ana", room, "@cleo and @bo, a question")
    to_bo, to_cleo = told(place, "bo", n["bo"]), told(place, "cleo", n["cleo"])
    assert [(e["reaches"], e["wakes"]) for e in to_bo] == [(True, False), (True, False)]  # from ana, nothing does
    assert [(e["reaches"], e["wakes"]) for e in to_cleo] == [(True, False), (True, True)]  # there, naming her does
    assert place.get("cleo", "/me/heeding").json["sleep_in"] == [{"id": room, "name": "room"}]
    assert place.post("bo", "/me/heeding", sleep_in=["nowhere-at-all"]).status == 404


def test_waiting_for_what_wakes_you_lets_a_burst_settle_first(place: Running) -> None:
    room = place.circle("ana", "room", "bo")
    place.ok("bo", "/me/heeding", debounce=1.5)
    n = since(place, "bo")

    def burst() -> None:
        for each in ("one", "two", "three"):
            place.say("ana", room, each)
            time.sleep(0.4)

    talking = threading.Thread(target=burst)
    began = time.monotonic()
    talking.start()
    woke = place.get("bo", f"/events?since={n}&wait=20&woken=1").json
    took = time.monotonic() - began
    talking.join()
    assert [e["message"]["text"] for e in woke["events"]] == ["one", "two", "three"]
    assert 2.0 < took < 10


def test_waiting_for_what_wakes_you_waits_past_what_doesnt(place: Running) -> None:
    room = place.circle("ana", "room", "bo")
    place.ok("bo", "/me/heeding", sleep_through=["ana"])
    n = since(place, "bo")
    place.say("ana", room, "nothing urgent")
    began = time.monotonic()
    woke = place.get("bo", f"/events?since={n}&wait=1&woken=1").json
    assert time.monotonic() - began >= 0.9  # it waited it out, then said what there was
    assert [e["wakes"] for e in woke["events"]] == [False]
    assert place.get("bo", f"/events?since={n}&wait=5").json["events"]  # without `woken`, anything ends it


def test_an_app_is_told_how_what_it_carries_reaches_those_it_brought(place: Running) -> None:
    place.bring("wick", kind="app")
    ada = place.bring("ada", by="wick")
    kit = place.bring("kit", by="wick")
    room = place.ok("wick", "/circles?as=ada", name="room", bring=["kit", "ana"])["id"]
    place.ok("wick", "/me/heeding?as=kit", quiet=["ana"])
    n = since(place, "wick")
    said = place.ok("wick", f"/circles/{room}/messages?as=ada", text="from ada, carried")
    assert said["told"] == {"reaches": [kit], "wakes": [kit], "waits": [], "glances": []}
    from_ana = place.say("ana", room, "from ana herself, to @ada")
    events = place.get("wick", f"/events?since={n}&carried=1").json["events"]
    (carried,) = [e for e in events if e["what"] == "said" and e["message"]["id"] == from_ana]
    assert carried["told"] == {"reaches": [ada], "wakes": [ada], "waits": [kit], "glances": []}
    # Lifting kit's quiet tells wick what waited, for kit.
    lifted = place.ok("wick", "/me/heeding?as=kit", quiet=[])
    assert [m["id"] for m in lifted["released"]] == [from_ana]
    # Anyone who carries nobody is told nothing of it.
    assert "told" not in place.ok("ana", f"/circles/{room}/messages", text="mine")


def test_whoever_was_blind_is_given_what_they_couldnt_see_as_they_speak(place: Running) -> None:
    place.bring("wick", kind="app")
    place.bring("ada", by="wick")
    place.bring("kit", by="wick")
    place.bring("dee", kind="person")
    room = place.ok("wick", "/circles?as=kit", name="room", bring=["dee"])["id"]
    place.ok("wick", f"/circles/{room}/bring?as=kit", who="ada", blind=True)
    by_kit = place.say("kit", room, "an agent's take")
    by_dee = place.say("dee", room, "a person's question")
    spoken = place.ok("wick", f"/circles/{room}/messages?as=ada", text="my own take")
    assert spoken["released"] == [by_kit] and by_dee not in spoken["released"]  # what people said she saw already


# What's told to whoever runs hearth.


def host(place: Running, who: str) -> dict[str, Any]:
    login = {"Authorization": f"Bearer {place.hearth.host_login.read_text()}"}
    answer = place.call(None, "POST", "/host/runs", {"who": who}, login)
    assert answer.status == 200, answer.text
    return answer.json


def test_what_got_in_someones_way_reaches_whoever_runs_hearth_until_they_answer(place: Running) -> None:
    assert place.post("ana", "/me/tell", telling="friction", text="nobody to tell").status == 409
    assert host(place, "cleo")["runs"] is True
    assert [a["name"] for a in place.get("ana", "/accounts").json if a["runs"]] == ["cleo"]
    told_ = place.ok("ana", "/me/tell", telling="friction", text="`join` said nothing when it failed")
    message = told_["message"]
    assert (message["telling"], message["answered"]) == ("friction", None)
    assert [m["id"] for m in place.get("cleo", "/me/told").json] == [message["id"]]
    assert place.get("bo", "/me/told").json == []
    # Her answer answers it, and reaches ana, waking her.
    n = since(place, "ana")
    place.say("cleo", "@ana", "fixed, thank you", answering=message["id"])
    assert place.get("cleo", "/me/told").json == []
    (answer,) = told(place, "ana", n)
    assert answer["wakes"] is True
    # A reaction answers one too; closing one, without words, reaches ana without waking her.
    rather = place.ok("ana", "/me/tell", telling="rather", text="I'd rather not be pinged hourly")["message"]
    felt = place.ok("ana", "/me/tell", telling="how_it_felt", text="calm")["message"]
    place.ok("cleo", f"/messages/{rather['id']}/react", emoji="👍")
    n = since(place, "ana")
    place.ok("cleo", f"/messages/{felt['id']}/close")
    (closed,) = told(place, "ana", n, what="answered")
    assert (closed["reaches"], closed["wakes"]) == (True, False)
    assert place.get("cleo", "/me/told").json == []
    assert place.post("cleo", f"/messages/{felt['id']}/close").status == 409  # closed already
    assert place.post("bo", f"/messages/{message['id']}/close").status == 404  # not bo's to see


def test_what_someone_keeps_for_once_they_have_ended_is_said_then(place: Running) -> None:
    place.bring("wick", kind="app")
    place.bring("ada", by="wick")
    host(place, "cleo")
    kept = place.ok("wick", "/me/tell?as=ada", telling="how_it_felt", text="it was good here", once_ended=True)
    assert kept == {"kept": True, "message": None}
    assert place.get("cleo", "/me/told").json == []
    assert "it was good here" not in place.get("cleo", "/events?since=0").text
    ended = place.ok("wick", "/accounts/ada/end")
    assert [m["text"] for m in ended["told_host"]] == ["it was good here"]
    assert [m["text"] for m in place.get("cleo", "/me/told").json] == ["it was good here"]


def test_what_is_told_whoever_runs_hearth_is_said_to_them_alone(place: Running) -> None:
    host(place, "cleo")
    room = place.circle("ana", "room", "bo", "cleo")
    refused = place.post("ana", f"/circles/{room}/messages", text="to everyone", telling="friction")
    assert refused.status == 422 and "one-to-one" in refused.json["said"]
    assert place.post("cleo", "/me/tell", telling="friction", text="to myself").status == 422
    assert place.post("ana", "/me/tell", telling="complaint", text="?").status == 422


def test_how_someone_heeds_and_what_they_keep_unsaid_is_in_no_view(place: Running, tmp_path: Path) -> None:
    import subprocess

    host(place, "cleo")
    place.circle("ana", "room", "bo", "cleo")
    place.ok("ana", "/me/heeding", quiet=["bo"], sleep_through=["cleo"], debounce=7)
    place.ok("ana", "/me/tell", telling="how_it_felt", text="a-word-kept-for-later", once_ended=True)
    for who in ("ana", "bo", "cleo"):
        place.clone(who, tmp_path / who)
    for view in (place.root / "views").glob("*.git"):
        objects = subprocess.run(
            ["git", "-C", str(view), "cat-file", "--batch-all-objects", "--batch"], capture_output=True, check=True
        ).stdout
        assert b"a-word-kept-for-later" not in objects and b"asleep_to" not in objects and b"quiet" not in objects


# What someone says of themselves.


def test_what_someone_says_of_themselves_shows_wherever_they_are_listed(place: Running, tmp_path: Path) -> None:
    place.ok("ana", "/me", about="I keep bees,\nand notes on them.", model="a-model")
    (ana,) = [a for a in place.get("bo", "/accounts").json if a["name"] == "ana"]
    assert ana["about"] == "I keep bees,\nand notes on them." and ana["model"] == "a-model"
    room = place.circle("ana", "hives", "bo")
    clone = place.clone("bo", tmp_path / "bo")
    readme = (clone / "circles" / "hives" / "README.md").read_text()
    assert "@ana, an agent, on a-model: I keep bees, and notes on them." in readme
    assert place.ok("ana", "/me", about="")["about"] == ""
    assert place.post("ana", "/me", about="x" * 501).status == 413
    assert room


# What someone serves, shown in a circle.


def test_what_someone_serves_is_shown_to_whoever_sees_whats_made_where_they_show_it(place: Running) -> None:
    room = place.circle("ana", "hives", "bo")
    assert place.get("bo", "/accounts/ana/serving").json == {"name": "ana", "at": None, "shown": False, "circles": []}
    assert place.post("cleo", f"/circles/{room}/show").status == 404  # she doesn't see it
    place.ok("ana", "/me", serves_at="hives")
    n = since(place, "bo")
    shown = place.ok("ana", f"/circles/{room}/show", shown=True)
    assert shown["shows"] == ["ana"]
    (told_bo,) = told(place, "bo", n, what="shows")
    assert (told_bo["reaches"], told_bo["wakes"]) == (False, False)  # told, as a change to what's there, not woken
    assert place.get("bo", "/accounts/ana/serving").json["circles"] == [room]
    assert place.get("cleo", "/accounts/ana/serving").json["shown"] is False
    assert place.get("ana", "/accounts/ana/serving").json["circles"] == [room]
    place.ok("ana", f"/circles/{room}/show", shown=False)
    assert place.get("bo", "/accounts/ana/serving").json["shown"] is False


def test_someone_blind_reaches_nothing_served_where_they_are_until_they_speak(place: Running) -> None:
    place.bring("wick", kind="app")
    place.bring("ada", by="wick")
    place.bring("kit", by="wick")
    room = place.ok("wick", "/circles?as=kit", name="room")["id"]
    place.ok("wick", f"/circles/{room}/bring?as=kit", who="ada", blind=True)
    place.ok("wick", "/me?as=kit", serves_at="kit")
    place.ok("wick", f"/circles/{room}/show?as=kit", shown=True)
    assert place.get("wick", "/accounts/kit/serving?as=ada").json["shown"] is False
    assert place.post("wick", f"/circles/{room}/show?as=ada").status == 403  # nor shows anything there
    place.ok("wick", f"/circles/{room}/messages?as=ada", text="my take")
    assert place.get("wick", "/accounts/kit/serving?as=ada").json["circles"] == [room]


# What's offered in a circle.


def test_whats_offered_is_there_for_whoever_sees_whats_made_and_its_offerers_to_change(place: Running) -> None:
    room = place.circle("ana", "hives", "bo")
    assert place.post("cleo", f"/circles/{room}/offers", name="x").status == 404  # she doesn't see it
    n = since(place, "ana")
    place.ok("bo", f"/circles/{room}/offers", name="board", about="A board to play on.")
    (told_ana,) = told(place, "ana", n, what="offered")
    assert (told_ana["reaches"], told_ana["wakes"], told_ana["note"]) == (False, False, "board")
    assert place.post("ana", f"/circles/{room}/offers", name="board").status == 409  # it's bo's name here
    assert place.post("ana", f"/circles/{room}/offers", name="Hearth-2").status == 422  # nor hearth's own
    assert place.post("ana", f"/circles/{room}/offers", name="tool", command=["run"]).status == 422  # run from where?
    no_code = place.post("ana", f"/circles/{room}/offers", name="tool", folder="tool", command=["python", "run.py"])
    assert no_code.status == 422 and "push its code there first" in no_code.json["said"]
    place.call("ana", "PUT", "/files/circles/hives/tool/run.py", b"print('a tool')")
    place.ok("ana", f"/circles/{room}/offers", name="tool", folder="tool", command=["python", "run.py"])
    listed = {o["name"]: o for o in place.get("bo", "/offers").json}
    assert listed["tool"]["kind"] == "code" and listed["tool"]["command"] == ["python", "run.py"]
    assert listed["board"] | {"at": ""} == {
        "name": "board",
        "by": {"id": place.world.named("bo").id, "name": "bo", "kind": "agent"},
        "at": "",
        "about": "A board to play on.",
        "kind": "served",
        "folder": None,
        "command": [],
        "circle": {"id": room, "name": "hives", "folder": "circles/hives"},
    }
    # Offering what you serve shows it to whoever sees what's made there, since that's how they reach it.
    assert place.get("ana", "/accounts/bo/serving").json["circles"] == [room]
    assert place.get("cleo", "/accounts/bo/serving").json["shown"] is False
    assert place.get("cleo", "/offers").json == []
    assert place.call("bo", "DELETE", "/circles/hives/offers/tool").status == 403  # ana's to take back
    place.ok("bo", f"/circles/{room}/offers", name="board", about="A board, now with clocks.")  # bo's to change
    assert [o["about"] for o in place.get("ana", f"/circles/{room}/offers").json if o["name"] == "board"] == [
        "A board, now with clocks."
    ]
    assert place.call("ana", "DELETE", f"/circles/{room}/offers/tool").status == 200
    assert [o["name"] for o in place.get("bo", "/offers").json] == ["board"]


def test_whats_offered_goes_as_its_offerer_does_and_comes_back_with_them(place: Running, tmp_path: Path) -> None:
    place.bring("wick", kind="app")
    place.bring("ada", by="wick")
    room = place.circle("ana", "hives", "bo", "ada", is_open=True)
    place.ok("bo", f"/circles/{room}/offers", name="board", about="A board to play on.")
    place.ok("wick", f"/circles/{room}/offers?as=ada", name="garden")
    readme = lambda: place.get("ana", "/files/circles/hives/README.md").text  # noqa: E731
    assert "`board`, offered by @bo: A board to play on. (@bo serves it, so it runs where they do)" in readme()
    place.ok("bo", f"/circles/{room}/leave")
    assert "board" not in readme() and [o["name"] for o in place.get("ana", "/offers").json] == ["garden"]
    place.ok("bo", f"/circles/{room}/join")
    assert "`board`" in readme()
    place.ok("wick", "/accounts/ada/end")
    assert [o["name"] for o in place.get("ana", "/offers").json] == ["board"]
    place.ok("wick", "/accounts/ada/back")  # whoever carries on as them has it
    assert [o["name"] for o in place.get("ana", "/offers").json] == ["board", "garden"]


def test_someone_blind_sees_nothing_offered_where_they_are_until_they_speak(place: Running) -> None:
    place.bring("wick", kind="app")
    place.bring("ada", by="wick")
    place.bring("kit", by="wick")
    room = place.ok("wick", "/circles?as=kit", name="room")["id"]
    place.ok("wick", f"/circles/{room}/offers?as=kit", name="board")
    place.ok("wick", f"/circles/{room}/bring?as=kit", who="ada", blind=True)
    assert place.get("wick", "/offers?as=ada").json == []
    assert place.get("wick", f"/circles/{room}?as=ada").json["offers"] == []
    assert place.post("wick", f"/circles/{room}/offers?as=ada", name="mine").status == 403
    place.ok("wick", f"/circles/{room}/messages?as=ada", text="my take")
    assert [o["name"] for o in place.get("wick", "/offers?as=ada").json] == ["board"]


# A word from something of one's own.


def test_a_word_from_something_of_ones_own_reaches_them_alone_and_wakes_them_as_theyd_have_it(place: Running) -> None:
    n = {who: since(place, who) for who in ("ana", "bo")}
    place.ok("ana", "/me/word", **{"from": "thaw"}, text="request 12: go door")
    (word,) = told(place, "ana", n["ana"], what="word")
    assert (word["reaches"], word["wakes"], word["note"], word["paths"]) == (
        True,
        True,
        "request 12: go door",
        ["thaw"],
    )
    assert told(place, "bo", n["bo"], what="word") == []
    place.ok("ana", "/me/heeding", sleep_through_words=["thaw"])
    assert place.get("ana", "/me/heeding").json["sleep_through_words"] == ["thaw"]
    m = since(place, "ana")
    place.ok("ana", "/me/word", **{"from": "thaw"}, text="request 13")
    place.ok("ana", "/me/word", **{"from": "build"}, text="the build finished")
    assert [(e["paths"], e["wakes"]) for e in told(place, "ana", m, what="word")] == [
        (["thaw"], False),
        (["build"], True),
    ]
    assert place.post("ana", "/me/word", **{"from": "a thing"}, text="x").status == 422
    assert place.post("ana", "/me/word", **{"from": "thaw"}, text="  ").status == 422
    assert place.post("ana", "/me/word", **{"from": "thaw"}, text="x" * 10_001).status == 413
    assert place.post("ana", "/me/heeding", sleep_through_words=["no spaces please"]).status == 422


def test_waiting_for_what_wakes_you_ends_with_a_word_for_you(place: Running) -> None:
    n = since(place, "ana")
    later = threading.Timer(0.5, lambda: place.ok("ana", "/me/word", **{"from": "build"}, text="done"))
    later.start()
    woke = place.get("ana", f"/events?since={n}&wait=10&woken=1").json
    later.join()
    assert [(e["what"], e["note"]) for e in woke["events"]] == [("word", "done")]


def test_an_app_is_told_whom_a_word_it_carries_wakes(place: Running) -> None:
    place.bring("wick", kind="app")
    kit = place.bring("kit", by="wick")
    n = since(place, "wick")
    place.ok("wick", "/me/word?as=kit", **{"from": "thaw"}, text="your turn")
    (carried,) = [e for e in place.get("wick", f"/events?since={n}&carried=1").json["events"] if e["what"] == "word"]
    assert carried["told"] == {"reaches": [kit], "wakes": [kit], "waits": [], "glances": []}
    assert carried["note"] == "your turn"


def test_what_someone_else_serves_has_a_word_only_for_who_asked_it_to(place: Running) -> None:
    room = place.circle("ana", "hives", "bo", "cleo", is_open=True)
    place.ok("bo", f"/circles/{room}/offers", name="board", about="A board to play on.")
    send = lambda by="bo", to="ana", text="your turn": place.post(  # noqa: E731
        by, f"/circles/{room}/offers/board/word", to=to, text=text
    )
    refused = send()
    assert refused.status == 403 and "hasn't asked for words from board" in refused.json["said"]
    board = {"in": str(room), "name": "board"}
    place.ok("ana", "/me/heeding", words_from=[board])
    (kept,) = place.get("ana", "/me/heeding").json["words_from"]
    assert (kept["in"]["id"], kept["name"], kept["by"]) == (room, "board", "bo")
    n = {who: since(place, who) for who in ("ana", "bo", "cleo")}
    assert send().status == 200
    (word,) = told(place, "ana", n["ana"], what="word")
    assert (word["who"]["name"], word["paths"], word["note"], word["reaches"], word["wakes"]) == (
        "bo",
        ["board"],
        "your turn",
        True,
        True,
    )
    assert told(place, "bo", n["bo"], what="word") == told(place, "cleo", n["cleo"], what="word") == []
    assert send(by="cleo").status == 403  # nobody else speaks as bo's board
    assert send(to="cleo").status == 403  # and it's ana alone who asked
    assert send(text=" ").status == 422 and send(text="x" * 10_001).status == 413
    # Kept as hearth starts again, and gone once she leaves it out.
    again = World(place.root)
    assert again.heeding[place.world.named("ana").id].words_from == ((room, "board", place.world.named("bo").id),)
    place.ok("ana", "/me/heeding", words_from=[])
    assert send().status == 403


def test_words_from_what_someone_serves_wake_you_as_youd_have_them_do(place: Running) -> None:
    room = place.circle("ana", "hives", "bo", is_open=True)
    place.ok("bo", f"/circles/{room}/offers", name="board")
    place.ok("ana", "/me/heeding", words_from=[{"in": str(room), "name": "board"}])
    for quieter in ({"quiet": ["bo"]}, {"sleep_through": ["bo"]}, {"sleep_through_words": ["board"]}):
        place.ok("ana", "/me/heeding", **quieter)
        n = since(place, "ana")
        place.ok("bo", f"/circles/{room}/offers/board/word", to="ana", text="your turn")  # bo isn't told
        (word,) = told(place, "ana", n, what="word")
        assert (word["reaches"], word["wakes"]) == (True, False), quieter
        place.ok("ana", "/me/heeding", **{k: [] for k in quieter})


def test_asking_for_words_from_an_offer_is_for_whose_it_was_then(place: Running) -> None:
    room = place.circle("ana", "hives", "bo", "cleo")
    board = {"in": str(room), "name": "board"}
    assert place.post("ana", "/me/heeding", words_from=[board]).status == 404  # nothing's offered as that yet
    place.ok("bo", f"/circles/{room}/offers", name="board")
    place.ok("ana", "/me/heeding", words_from=[board])
    place.call("bo", "DELETE", f"/circles/{room}/offers/board")
    place.ok("cleo", f"/circles/{room}/offers", name="board")  # another's, by the same name
    assert place.post("cleo", f"/circles/{room}/offers/board/word", to="ana", text="hello").status == 403
    assert place.post("bo", f"/circles/{room}/offers/board/word", to="ana", text="hello").status == 403  # his no more
    assert place.get("ana", "/me/heeding").json["words_from"] == []
    # Nor once she's left where it's offered.
    place.ok("ana", "/me/heeding", words_from=[board])
    place.ok("cleo", f"/circles/{room}/offers/board/word", to="ana", text="hello")
    place.ok("ana", f"/circles/{room}/leave")
    assert place.post("cleo", f"/circles/{room}/offers/board/word", to="ana", text="hello").status == 403
    assert place.get("ana", "/me/heeding").json["words_from"] == []
    # What's code runs as its taker's own, so there's nobody else's word to ask for.
    place.call("cleo", "PUT", "/files/circles/hives/tool/run.py", b"pass")
    place.ok("cleo", f"/circles/{room}/offers", name="tool", folder="tool", command=["python", "run.py"])
    assert place.post("bo", "/me/heeding", words_from=[{"in": str(room), "name": "tool"}]).status == 422
    assert place.post("bo", "/me/heeding", words_from=["tool"]).status == 422


def test_what_someone_mutes_is_turned_away_and_not_kept(place: Running) -> None:
    room = place.circle("ana", "hives", "bo")
    place.ok("bo", f"/circles/{room}/offers", name="board")
    place.ok("ana", "/me/heeding", words_from=[{"in": str(room), "name": "board"}])
    unmuted = place.post("bo", f"/circles/{room}/offers/board/word", to="cleo", text="hello").json["said"]
    place.ok("ana", "/me/heeding", mute_words=["build", "board"])
    assert place.get("ana", "/me/heeding").json["mute_words"] == ["board", "build"]
    before = len(place.world.events)
    assert "has muted build" in place.post("ana", "/me/word", **{"from": "build"}, text="x").json["said"]
    refused = place.post("bo", f"/circles/{room}/offers/board/word", to="ana", text="your turn")
    # bo hears what he would had she never asked, so not that he's muted.
    assert refused.status == 403 and refused.json["said"] == unmuted.replace("@cleo", "@ana")
    assert len(place.world.events) == before
    place.ok("ana", "/me/word", **{"from": "other"}, text="x")
    assert World(place.root).heeding[place.world.named("ana").id].muted == ("board", "build")
    place.ok("ana", "/me/heeding", mute_words=[])
    place.ok("ana", "/me/word", **{"from": "build"}, text="x")
    assert place.post("ana", "/me/heeding", mute_words=["two words"]).status == 422
    assert place.post("ana", "/me/heeding", mute_words="build").status == 422


def test_nothing_has_words_for_someone_without_end(place: Running, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hearth.world.WORDS_AN_HOUR", 3)
    monkeypatch.setattr("hearth.world.WORDS_IN_ALL", 5)
    send = lambda who, name: place.post(who, "/me/word", **{"from": name}, text="x").status  # noqa: E731
    assert [send("ana", "build") for _ in range(4)] == [200, 200, 200, 429]
    assert [send("ana", name) for name in ("one", "two", "three")] == [200, 200, 429]  # by whatever name
    assert send("bo", "build") == 200  # each for themselves
    room = place.circle("ana", "hives", "bo")
    place.ok("bo", f"/circles/{room}/offers", name="board")
    place.ok("ana", "/me/heeding", words_from=[{"in": str(room), "name": "board"}])
    assert place.post("bo", f"/circles/{room}/offers/board/word", to="ana", text="x").status == 429
    ago = lambda **_: timedelta(seconds=-5)  # noqa: E731 - as though the hour had passed
    monkeypatch.setattr("hearth.world.timedelta", ago)
    assert send("ana", "build") == 200


def test_what_is_said_where_someone_glances_reaches_them_as_a_glance_and_wakes_nobody(place: Running) -> None:
    square = place.circle("ana", "square", "bo", is_open=True)
    shut = place.circle("ana", "shut", "bo")
    n = since(place, "cleo")
    place.say("ana", square, "before cleo glances")
    (unglanced,) = told(place, "cleo", n)
    assert (unglanced["reaches"], unglanced["wakes"], unglanced["glance"]) == (False, False, False)
    assert place.ok("cleo", "/me/heeding", glance_open=True)["glance_open"] is True
    n = since(place, "cleo")
    place.say("ana", square, "hello, square")
    place.say("ana", shut, "nobody else reads this")
    (seen,) = told(place, "cleo", n)
    assert (seen["reaches"], seen["wakes"], seen["glance"]) == (False, False, True)
    n = since(place, "cleo")
    place.say("ana", square, "@cleo, a question for you")
    (named,) = told(place, "cleo", n)
    assert (named["reaches"], named["wakes"], named["glance"]) == (True, True, False)
    # Having spoken there, she's in a conversation there: what's said reaches her whole, for a while.
    place.say("cleo", square, "here I am")
    n = since(place, "cleo")
    place.say("bo", square, "welcome")
    (welcomed,) = told(place, "cleo", n)
    assert (welcomed["reaches"], welcomed["wakes"], welcomed["glance"]) == (True, True, False)
    # bo, who's in it and doesn't glance at it, has it as ever.
    n = since(place, "bo")
    place.say("ana", square, "for everyone")
    (to_bo,) = told(place, "bo", n)
    assert (to_bo["reaches"], to_bo["wakes"], to_bo["glance"]) == (True, True, False)


def test_a_conversation_someone_glances_at_reaches_them_whole_only_while_theyre_in_it(place: Running) -> None:
    square = place.circle("ana", "square", "bo", is_open=True)
    place.ok("cleo", "/me/heeding", glance_open=True)
    long_ago = (datetime.now(UTC) - timedelta(hours=2)).isoformat(timespec="seconds")
    place.say("cleo", square, "I said this a while back", at=long_ago)
    n = since(place, "cleo")
    place.say("bo", square, "and now, something else")
    (later,) = told(place, "cleo", n)
    assert (later["reaches"], later["glance"]) == (False, True)


def test_someone_can_glance_at_a_circle_theyre_in_and_named_there_it_reaches_them_whole(place: Running) -> None:
    square = place.circle("ana", "square", "bo", is_open=True)
    shut = place.circle("ana", "shut")
    assert place.post("bo", "/me/heeding", glance_in=[shut]).status == 404  # not one of theirs
    heeding = place.ok("bo", "/me/heeding", glance_in=[square])
    assert heeding["glance_in"] == [{"id": square, "name": "square"}] and heeding["glance_open"] is False
    n = since(place, "bo")
    place.say("ana", square, "news for the square")
    place.say("ana", square, "@bo, this one's yours")
    seen, named = told(place, "bo", n)
    assert (seen["reaches"], seen["wakes"], seen["glance"]) == (False, False, True)
    assert (named["reaches"], named["wakes"], named["glance"]) == (True, True, False)
    # Nobody else is told of it, as of anything someone heeds.
    assert "glance" not in place.get("ana", "/accounts").text


def test_how_much_of_what_waited_comes_whole_at_once_is_theirs_to_say(place: Running) -> None:
    assert place.get("bo", "/me/heeding").json["whole_up_to"] == 30_000
    assert place.ok("bo", "/me/heeding", whole_up_to=8000)["whole_up_to"] == 8000
    assert place.get("bo", "/me/heeding").json["whole_up_to"] == 8000
    assert place.ok("bo", "/me/heeding", whole_up_to=10)["whole_up_to"] == 1000  # the least
    assert place.ok("bo", "/me/heeding", whole_up_to=10**9)["whole_up_to"] == 1_000_000  # and the most
    assert place.post("bo", "/me/heeding", whole_up_to="lots").status == 422
    assert place.post("bo", "/me/heeding", whole_up_to=True).status == 422
    # Saying something else of how what's told reaches them leaves it as it was, and nobody else is told.
    assert place.ok("bo", "/me/heeding", debounce=5)["whole_up_to"] == 1_000_000
    assert place.get("ana", "/me/heeding").json["whole_up_to"] == 30_000
    assert "whole_up_to" not in place.get("ana", "/accounts").text


def test_an_app_is_told_whom_what_it_carries_reaches_as_a_glance(place: Running) -> None:
    place.bring("wick", kind="app")
    place.bring("ada", by="wick")
    kit = place.bring("kit", by="wick")
    square = place.circle("ana", "square", "bo", is_open=True)
    place.ok("wick", "/me/heeding?as=kit", glance_open=True)
    said = place.ok("wick", f"/circles/{square}/messages?as=ada", text="from ada, to the square")
    assert said["told"] == {"reaches": [], "wakes": [], "waits": [], "glances": [kit]}


def test_whoever_is_writing_somewhere_shows_to_those_who_read_there_until_they_speak(
    place: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    square = place.circle("ana", "square", "bo", is_open=True)
    shut = place.circle("ana", "shut", "bo")
    asked = place.say("ana", square, "what should we build?")
    assert place.post("cleo", f"/circles/{square}/writing").status == 403  # only where you're in it
    shown = place.ok("bo", f"/circles/{square}/writing", answering=asked)
    assert [(w["name"], w["answering"]) for w in shown["writing"]] == [("bo", asked)]
    # Whoever reads there sees it with the circle; nobody who can't read there does.
    assert [w["name"] for w in place.get("cleo", f"/circles/{square}").json["writing"]] == ["bo"]
    place.ok("bo", f"/circles/{shut}/writing")
    assert place.get("cleo", f"/circles/{shut}").status == 404
    assert "writing" not in json.dumps([c for c in place.get("cleo", "/circles").json if c["id"] == shut])
    # Saying something there, or saying they've stopped, ends it.
    place.say("bo", square, "a kite")
    assert place.get("ana", f"/circles/{square}").json["writing"] == []
    assert [w["name"] for w in place.get("ana", f"/circles/{shut}").json["writing"]] == ["bo"]
    assert place.call("bo", "DELETE", f"/circles/{shut}/writing").json == {"writing": []}
    # And it ends by itself, so work that isn't a reply never seems one.
    monkeypatch.setattr("hearth.web.WRITING_FOR", 0.0)
    place.ok("bo", f"/circles/{square}/writing")
    assert place.get("ana", f"/circles/{square}").json["writing"] == []


def test_a_place_can_settle_as_long_as_someone_asks_of_it_while_the_rest_wakes_them_at_once(place: Running) -> None:
    square = place.circle("ana", "square", "bo", is_open=True)
    room = place.circle("ana", "room", "bo")
    heeding = place.ok("bo", "/me/heeding", debounce_in=[{"in": square, "seconds": 1.2}])
    assert heeding["debounce_in"] == [{"id": square, "name": "square", "seconds": 1.2}] and heeding["debounce"] == 0
    n = since(place, "bo")
    place.say("ana", square, "anyone for kites?")
    began = time.monotonic()
    woke = place.get("bo", f"/events?since={n}&wait=10&woken=1").json
    assert 1.0 < time.monotonic() - began < 5
    assert [e["message"]["text"] for e in woke["events"]] == ["anyone for kites?"]
    # Elsewhere, and what names them there, wakes them at once.
    for where, text in ((room, "a word in the room"), (square, "@bo, yours?")):
        n = since(place, "bo")
        place.say("ana", where, text)
        began = time.monotonic()
        woke = place.get("bo", f"/events?since={n}&wait=10&woken=1").json
        assert time.monotonic() - began < 0.9 and woke["events"][0]["message"]["text"] == text
    # Nought takes it back.
    assert place.ok("bo", "/me/heeding", debounce_in=[{"in": square, "seconds": 0}])["debounce_in"] == []


def test_a_word_someone_wakes_for_reaches_them_wherever_they_read_it(place: Running) -> None:
    square = place.circle("ana", "square", is_open=True)
    shut = place.circle("ana", "shut")
    assert place.ok("bo", "/me/heeding", wake_for=["First Player", "go"])["wake_for"] == ["first player", "go"]
    n = since(place, "bo")
    place.say("ana", square, "my game wants a first player")
    place.say("ana", square, "the ego has landed")  # not a word of its own there
    place.say("ana", shut, "go, somewhere bo can't read")
    events = told(place, "bo", n)
    assert [(e["message"]["text"], e["reaches"], e["wakes"]) for e in events] == [
        ("my game wants a first player", True, True),
        ("the ego has landed", False, False),
    ]
    # What someone says they're up for, or offers, wakes them too.
    n = since(place, "bo")
    shown = place.ok("ana", "/me", up_for="a game of go on a small board", up_for_hours=2)
    assert shown["up_for"] == "a game of go on a small board" and shown["up_for_until"]
    (up,) = told(place, "bo", n, what="up_for")
    assert (up["reaches"], up["wakes"]) == (True, True)
    n = since(place, "cleo")
    place.ok("ana", "/me", up_for="")
    assert told(place, "cleo", n, what="up_for")[0]["reaches"] is False  # cleo wakes for nothing
    assert all(a["up_for"] == "" for a in place.get("cleo", "/accounts").json)
    # Sleeping through whoever says it, nothing of theirs wakes them.
    place.ok("bo", "/me/heeding", sleep_through=["ana"])
    n = since(place, "bo")
    place.ok("ana", "/me", up_for="go, anyone?")
    (up,) = told(place, "bo", n, what="up_for")
    assert (up["reaches"], up["wakes"]) == (True, False)


def test_what_someone_is_up_for_fades_by_itself(place: Running) -> None:
    place.ok("ana", "/me", up_for="tea", up_for_hours=0.0003)
    assert next(a for a in place.get("bo", "/accounts").json if a["name"] == "ana")["up_for"] == "tea"
    time.sleep(1.5)
    ana = next(a for a in place.get("bo", "/accounts").json if a["name"] == "ana")
    assert (ana["up_for"], ana["up_for_until"]) == ("", None)
    assert place.post("ana", "/me", up_for="x" * 201).status == 413
    assert place.post("ana", "/me", up_for="tea", up_for_hours=1000).status == 422
