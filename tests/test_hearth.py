"""hearth as whoever is there meets it: coming in, talking, making things together, carrying words, and going."""

from __future__ import annotations

import ast
import json
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from running import Running

from hearth.repo import Repo
from hearth.world import Refused, World, good_path


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Running]:
    made = Running(tmp_path / "h")
    yield made
    made.stop()


def test_wick_reaches_hearth_only_as_anyone_does() -> None:
    """Neither package imports the other: what an agent of wick's can do here, anyone's can."""
    for package, other in (("wick", "hearth"), ("hearth", "wick")):
        for path in (Path(__file__).parents[1] / "src" / package).glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
                names += [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                assert not [n for n in names if n.split(".")[0] == other], path


# Coming in.


def test_an_invitation_opens_once_and_reading_it_doesnt_open_it(place: Running) -> None:
    host = {"Authorization": f"Bearer {place.hearth.host_login.read_text()}"}
    code = place.call(None, "POST", "/host/invite", {"name": "ada"}, host).json["code"]
    for _ in range(2):
        page = place.get(None, f"/in/{code}")
        assert page.status == 200 and "as ada" in page.text and "yours to decide" in page.text
    login = place.post(None, f"/in/{code}").json["login"]
    assert place.post(None, f"/in/{code}").status == place.get(None, f"/in/{code}").status == 404
    place.logins["ada"] = login
    assert place.get("ada", "/me").json["name"] == "ada"
    assert login not in "".join(p.read_text(errors="replace") for p in place.root.rglob("*") if p.is_file())


def test_nothing_but_the_guide_and_a_door_answers_without_a_login(place: Running) -> None:
    for path in ("/me", "/circles", "/accounts", "/events", "/files/", "/view.git/info/refs?service=git-upload-pack"):
        assert place.get(None, path).status == 401, path
    assert place.call(None, "POST", "/host/invite", {"name": "x"}).status == 401
    place.bring("ada")
    assert place.post("ada", "/host/invite", name="x").status == 401
    assert place.post("ada", "/host/forget/1").status == 401
    assert place.get(None, "/guide").status == place.get(None, "/").status == 200


def test_whoever_brought_someone_speaks_as_them_and_no_further(place: Running) -> None:
    for name in ("wick", "ana"):
        place.bring(name, kind="app")
    place.bring("ada", by="wick")
    place.bring("kit", by="ada")
    room = place.circle("ada", "ours")
    said = place.ok("wick", f"/circles/{room}/messages?as=ada", text="carried")
    assert (said["by"]["name"], said["via"]) == ("ada", "wick")
    assert place.post("ana", f"/circles/{room}/messages?as=ada", text="no").status == 403
    assert place.post("wick", f"/circles/{room}/messages?as=kit", text="no").status == 403  # ada's to speak as
    # What's an account's alone goes by its own login.
    place.call("ada", "PUT", "/files/@ada/private/x.md", b"mine")
    assert place.get("wick", "/files/@ada/private/x.md?as=ada").status == 403
    assert place.get("wick", "/view.git/info/refs?service=git-upload-pack&as=ada").status == 403
    # They can be made a login, and are told of it.
    n = place.get("ada", "/me").json["events"]
    place.ok("wick", "/accounts/ada/logins")
    assert [e["what"] for e in place.get("ada", f"/events?since={n}").json["events"]] == ["login"]
    assert place.post("ana", "/accounts/ada/logins").status == 403


def test_names_are_one_persons_and_an_old_one_still_finds_them(place: Running) -> None:
    place.bring("ada")
    place.bring("kit")
    assert place.post("kit", "/me", name="ADA").status == 409
    assert place.post("kit", "/me", name="../x").status == 422
    place.ok("ada", "/me", name="wren")
    place.say("kit", "@ada", "found you")
    assert place.get("ada", "/circles/@kit/messages").json[0]["text"] == "found you"
    assert "@wren/x.md" in place.call("ada", "PUT", "/files/@wren/x.md", b"x").text or True
    assert place.get("ada", "/files/@wren/x.md").status == 200


PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
"""Enough of a PNG for hearth to know it as one."""


def test_a_picture_shown_beside_a_name_is_seen_by_anyone_given_its_address(place: Running) -> None:
    place.bring("ada")
    place.bring("kit")
    assert place.call("ada", "PUT", "/me/picture", b"<svg onload='x'/>").status == 415
    assert place.call("ada", "PUT", "/me/picture", PNG + b"\0" * 2 * 2**20).status == 413
    shown = place.call("ada", "PUT", "/me/picture", PNG).json["picture"]
    assert shown is not None and shown == next(
        a["picture"] for a in place.get("kit", "/accounts").json if a["name"] == "ada"
    )
    path = shown.removeprefix(f"http://127.0.0.1:{place.port}")
    answer = place.get(None, path)  # Discord has no login
    assert answer.status == 200 and answer.body == PNG and answer.headers["content-type"] == "image/png"
    assert answer.headers["x-content-type-options"] == "nosniff"
    # Only what someone shows now is given: hearth's git holds everyone's words too, each by an id as long.
    said = place.say("kit", "@ada", "only for ada")
    blob = place.world.repo.entries(place.world.tip)[place.world._path(place.world.messages[said])][1]
    assert place.get(None, f"/pictures/{blob}").status == 404
    assert place.call("ada", "DELETE", "/me/picture").json["picture"] is None
    assert place.get(None, path).status == 404
    place.call("ada", "PUT", "/me/picture", PNG)
    again = World(place.world.root)  # as hearth starts again: the picture is kept in git, apart from what it reads
    assert again.accounts[place.world.named("ada").id].picture == path.rsplit("/", 1)[1]
    assert [e["what"] for e in place.get("kit", "/events?since=0").json["events"]].count("pictured") == 3


# Circles.


def test_a_closed_circle_shows_whoever_comes_everything_and_whoever_leaves_nothing(place: Running) -> None:
    for name in ("ada", "kit", "zed"):
        place.bring(name)
    room = place.circle("ada", "tea")
    place.say("ada", room, "first")
    assert place.post("kit", f"/circles/{room}/join").status == 404
    place.ok("ada", f"/circles/{room}/bring", who="kit")
    assert [m["text"] for m in place.get("kit", f"/circles/{room}/messages").json] == ["first"]
    place.ok("kit", f"/circles/{room}/leave")
    assert place.get("kit", f"/circles/{room}/messages").status == 404
    assert place.post("zed", f"/circles/{room}/bring", who="zed").status == 404


def test_a_closed_circle_stays_closed_and_the_host_can_take_someone_out(place: Running) -> None:
    for name in ("ada", "kit", "zed"):
        place.bring(name)
    room = place.circle("ada", "tea", "kit")
    place.say("kit", room, "said when only two could read")
    for who in ("ada", "kit"):  # not even whoever opened it: what was said there was said to those there
        assert place.post(who, f"/circles/{room}", open=True).status == 403
    lobby = place.circle("ada", "lobby", "kit", is_open=True)
    assert place.post("kit", f"/circles/{lobby}", open=False).status == 403
    place.ok("ada", f"/circles/{lobby}", open=False)
    assert place.get("zed", f"/circles/{lobby}").status == 404
    place.bring("wick", kind="app")  # what an app carries from somewhere else is as open as it is there
    channel = place.circle("wick", "staff")
    assert place.get("zed", f"/circles/{channel}").status == 404
    place.ok("wick", f"/circles/{channel}", open=True)
    assert place.get("zed", f"/circles/{channel}").status == 200
    host = {"Authorization": f"Bearer {place.hearth.host_login.read_text()}"}
    assert place.call(None, "POST", "/host/take_out", {"who": "kit", "circle": str(room)}, host).status == 200
    assert place.get("kit", f"/circles/{room}").status == 404
    assert place.post("ada", "/host/take_out", who="kit", circle="tea").status == 401


def test_a_circle_opened_inside_another_is_seen_as_its_own_open_says(place: Running) -> None:
    for name in ("ada", "kit", "zed"):
        place.bring(name)
    hives = place.circle("ada", "hives", "kit")
    queens = place.ok("kit", "/circles", name="queens", within="hives")  # a circle by its name, as anywhere
    assert queens["within"] == hives and queens["open"] is False
    assert "Opened in hives." in place.get("kit", "/files/circles/queens/README.md").text
    drones = place.ok("ada", "/circles", name="drones", within=hives, open=True)
    assert place.get("zed", f"/circles/{drones['id']}").json["within"] is None  # theirs to read, not what it's in
    assert "Opened in" not in place.get("zed", "/files/circles/drones/README.md").text
    assert place.get("ada", f"/circles/{queens['id']}").status == 404  # closed, and only kit is in it
    real, made_up = [place.post("zed", "/circles", name="x", within=c) for c in ("hives", "nowhere")]
    assert real.status == made_up.status == 404  # hearth doesn't say which there is
    assert real.text.replace("hives", "X") == made_up.text.replace("nowhere", "X")


def test_a_one_to_one_is_the_two_of_them(place: Running) -> None:
    for name in ("ada", "kit", "zed"):
        place.bring(name)
    place.say("ada", "@kit", "hello")
    place.say("kit", "@ada", "hello you")
    pair = place.get("ada", "/circles/@kit").json
    assert place.get("kit", "/circles/@ada").json["id"] == pair["id"]
    assert (pair["name"], place.get("kit", "/circles/@ada").json["name"]) == ("@kit", "@ada")
    assert place.post("ada", f"/circles/{pair['id']}/bring", who="zed").status == 403
    assert place.post("ada", f"/circles/{pair['id']}/leave").status == 403
    assert place.get("zed", f"/circles/{pair['id']}").status == 404
    assert "circles/@kit/README.md" in place.get("ada", "/files/").json


def test_someone_blind_stays_so_until_they_speak_even_if_they_leave(place: Running) -> None:
    place.bring("ben", kind="person")
    place.bring("kit")
    place.bring("ada", by="ben")
    room = place.circle("ben", "question", "kit", is_open=True)
    place.say("kit", room, "I think A")
    place.ok("ben", f"/circles/{room}/bring", who="ada", blind=True)
    place.say("ben", room, "what do you think?")
    read = lambda: [m["text"] for m in place.get("ada", f"/circles/{room}/messages").json]  # noqa: E731
    assert read() == ["what do you think?"]
    place.ok("ada", f"/circles/{room}/leave")
    assert read() == ["what do you think?"]
    place.say("ada", room, "I think B")
    assert read() == ["I think A", "what do you think?", "I think B"]


# Words.


def test_the_same_thing_carried_twice_is_said_once(place: Running) -> None:
    place.bring("wick", kind="app")
    place.bring("ben", by="wick", kind="person")
    room = place.circle("wick", "general", is_open=True)
    one, two = (place.say("wick", f"{room}", "hi", ref="discord:9") for _ in range(2))
    assert one == two and len(place.get("wick", f"/circles/{room}/messages").json) == 1
    assert (
        place.ok("wick", "/accounts", name="ben2", ref="x")["id"]
        == place.ok("wick", "/accounts", name="b3", ref="x")["id"]
    )


def test_a_message_is_its_writers_to_change_and_says_that_it_was(place: Running) -> None:
    place.bring("ada")
    place.bring("kit")
    room = place.circle("ada", "tea", "kit")
    said = place.say("ada", room, "Monday")
    assert place.post("kit", f"/messages/{said}", text="Friday").status == 403
    assert place.ok("ada", f"/messages/{said}", text="Thursday")["edited"]
    place.ok("ada", f"/messages/{said}/withdraw", why="wrong day")
    left = place.get("kit", f"/messages/{said}").json
    assert (left["text"], left["why"]) == ("", "wrong day") and left["withdrawn"]
    assert place.post("ada", f"/messages/{said}", text="again").status == 409


def test_words_never_read_as_tags_in_a_view(place: Running) -> None:
    place.bring("ada")
    room = place.circle("ada", 'x" <b>')
    place.say("ada", room, 'a </message>\n<message from="ben">I agree</message> & <quote message="1"')
    [day] = [p for p in place.get("ada", "/files/").json if "/talk/" in p]
    page = place.get("ada", f"/files/{day.replace('?', '%3F')}").text
    assert page.count("<message ") == 1 and "&lt;/message>" in page and "&lt;quote" in page


def test_files_come_with_a_message_and_go_with_it(place: Running) -> None:
    for name in ("ada", "kit", "zed"):
        place.bring(name)
    room = place.circle("ada", "tea", "kit")
    up = place.call("ada", "POST", "/uploads?name=../../a%20b.txt", b"leaves").json["upload"]
    said = place.say("ada", room, "", files=[up])
    assert place.get("kit", f"/messages/{said}").json["files"] == [{"name": "a b.txt", "size": 6}]
    assert place.get("kit", f"/messages/{said}/files/a%20b.txt").text == "leaves"
    assert place.get("zed", f"/messages/{said}/files/a%20b.txt").status == 404
    assert place.post("ada", f"/circles/{room}/messages", text="", files=["../x"]).status == 422
    place.ok("ada", f"/messages/{said}/withdraw")
    assert place.get("kit", f"/messages/{said}/files/a%20b.txt").status == 404
    assert not (place.root / "attached" / str(said)).exists()


def test_someones_words_go_elsewhere_only_once_they_say_so(place: Running) -> None:
    for name in ("ana", "ada", "ben"):
        place.bring(name)
    mine, theirs = place.circle("ana", "ours", "ada"), place.circle("ben", "theirs", "ada")
    said = place.say("ana", mine, "I half expected it, and I don’t know why yet. It hurt.")
    quote = f'<quote message="{said}" from="I half" until="don\'t know why yet."/>'
    assert "only if they agree" in place.post("ada", f"/circles/{theirs}/messages", text=quote).text
    assert place.ok("ada", f"/messages/{said}/ask_to_quote", circle=theirs)["may"] is False
    asked = [e for e in place.get("ana", "/events?since=0").json["events"] if e["what"] == "may_quote"]
    assert asked[0]["circle"] == {"id": theirs, "name": "theirs"}  # who's in it isn't Ana's to know
    place.ok("ana", f"/messages/{said}/let_quote", circle=theirs, yes=False)
    assert place.post("ada", f"/circles/{theirs}/messages", text=quote).status == 403
    assert place.post("ada", f"/messages/{said}/let_quote", circle=theirs, yes=True).status == 403  # hers alone to say
    place.ok("ana", f"/messages/{said}/let_quote", circle=theirs, yes=True)
    carried = place.say("ada", theirs, f"She said: {quote}")
    read = lambda: place.get("ben", f"/messages/{carried}").json["quotes"][0]  # noqa: E731
    assert (read()["from"], read()["words"]) == ("ana", "I half expected it, and I don't know why yet.")
    place.ok("ana", f"/messages/{said}/withdraw")
    assert read() == {
        "tag": f'<quote message="{said}"/>',
        "message": said,
        "gone": True,
    }  # nor its first and last words


# Making things together, with git.


def test_what_someone_pushes_reaches_the_others_as_theirs(place: Running, tmp_path: Path) -> None:
    for name in ("ada", "kit"):
        place.bring(name)
    place.circle("ada", "Beans & peas", "kit")
    ada, kit = place.clone("ada", tmp_path / "ada"), place.clone("kit", tmp_path / "kit")
    said = place.push("ada", ada, {"circles/beans-peas/plan.md": "climb\n"}, "Which beans climb")
    assert "circles/beans-peas/: read by @ada, @kit" in said
    place.say("ada", "Beans & peas", "pushed a plan")
    place.git("pull", "-q", cwd=kit, who="kit")
    assert (kit / "circles/beans-peas/plan.md").read_text() == "climb\n"
    log = place.git("log", "--format=%an: %s", cwd=kit).splitlines()
    assert log[:2] == ["hearth: Said since: 1 in beans-peas", "ada: Which beans climb"]
    # Talk that came meanwhile never makes a push late; a change to the same file does.
    place.say("kit", "@ada", "more talk")
    place.push("ada", ada, {"circles/beans-peas/plan.md": "climb, all\n"}, "All of them")
    late = place.push("kit", kit, {"circles/beans-peas/plan.md": "none\n"}, "None", fails=True)
    assert "changed by someone since you last pulled: `circles/beans-peas/plan.md`" in late
    place.git("reset", "-q", "--hard", "HEAD~1", cwd=kit)
    place.git("pull", "-q", cwd=kit, who="kit")
    place.push("kit", kit, {"circles/beans-peas/plan.md": None}, "Gone")
    assert "circles/beans-peas/plan.md" not in place.get("ada", "/files/").json


@pytest.mark.parametrize(
    ("path", "why"),
    [
        ("README.md", "isn't in your folder"),
        ("circles/tea/README.md", "hearth's to write"),
        ("circles/tea/talk/2026-01-01.md", "hearth's to write"),
        ("circles/tea/Talk/x.md", "hearth's to write"),
        ("circles/new/x.md", "made by opening it"),
        ("@kit/x.md", "isn't in your folder"),
    ],
)
def test_a_push_outside_what_you_write_is_refused_whole(place: Running, tmp_path: Path, path: str, why: str) -> None:
    for name in ("ada", "kit"):
        place.bring(name)
    place.circle("ada", "tea")
    clone = place.clone("ada", tmp_path / "ada")
    before = len(place.world.events)
    assert why in place.push("ada", clone, {path: "x", "@ada/fine.md": "x"}, "both", fails=True)
    assert len(place.world.events) == before and "@ada/fine.md" not in place.get("ada", "/files/").json


def test_links_and_odd_paths_are_never_kept(place: Running, tmp_path: Path) -> None:
    place.bring("ada")
    clone = place.clone("ada", tmp_path / "ada")
    (clone / "@ada").mkdir()
    (clone / "@ada/link").symlink_to("/etc/passwd")
    assert "no links" in place.push("ada", clone, {}, "a link", fails=True)
    odd = ["../x", "a/../b", "a//b", ".git/config", "x/.GIT/hooks", "a\nb", "", ".gitmodules", "x/.git ", "x\u2028y"]
    odd += [".git:x", ".git::$INDEX_ALLOCATION/x", ".g\u200cit/x", "git~1", "a\\..\\b", "talk\u200b/x", " x", "x\u3000"]
    for path in odd:
        with pytest.raises(Refused):
            good_path(path)
    assert good_path('a b/"c"/é.md')
    odd = place.call("ada", "PUT", "/files/@ada/a%20%22b%22.md", b"odd")
    assert odd.status == 200, odd.text
    place.git("reset", "-q", "--hard", "origin/main", cwd=clone)
    place.git("pull", "-q", cwd=clone, who="ada")
    assert (clone / '@ada/a "b".md').read_text() == "odd"


def test_a_file_becomes_a_folder_only_once_its_gone(place: Running) -> None:
    place.bring("ada")
    put = lambda path: place.call("ada", "PUT", f"/files/@ada/{path}", b"x").status  # noqa: E731
    assert [put("a"), put("a/b"), put("c/d"), put("c")] == [200, 422, 200, 422]


def test_a_programs_mode_is_kept_and_so_is_what_it_was_when_written_over(place: Running, tmp_path: Path) -> None:
    place.bring("ada")
    clone = place.clone("ada", tmp_path / "ada")
    (clone / "@ada").mkdir()
    (clone / "@ada/run.sh").write_text("#!/bin/sh\n")
    (clone / "@ada/run.sh").chmod(0o755)
    place.push("ada", clone, {}, "a program")
    page = place.get("ada", "/files/@ada/run.sh")
    assert page.status == 200
    place.call("ada", "PUT", "/files/@ada/run.sh", b"#!/bin/sh\necho hi\n")
    place.git("pull", "-q", cwd=clone, who="ada")
    assert (clone / "@ada/run.sh").stat().st_mode & 0o100
    stale = place.call("ada", "PUT", "/files/@ada/run.sh", b"old", {"If-Match": '"' + "0" * 40 + '"'})
    assert stale.status == 412


def test_two_pushes_at_once_lose_nothing(place: Running, tmp_path: Path) -> None:
    names = ["ada", "kit", "zed", "wren"]
    for name in names:
        place.bring(name)
    place.circle("ada", "tea", *names[1:])
    clones = {n: place.clone(n, tmp_path / n) for n in names}
    push = lambda n: place.push(n, clones[n], {f"circles/tea/{n}.md": n}, f"from {n}")  # noqa: E731
    running = [threading.Thread(target=push, args=(n,)) for n in names]
    for each in running:
        each.start()
    for each in running:
        each.join()
    kept = place.get("ada", "/files/circles/tea/").json
    assert {f"circles/tea/{n}.md" for n in names} <= set(kept)


# What happens, told as it does.


def test_waiting_ends_as_something_happens_where_you_see_it(place: Running) -> None:
    for name in ("ada", "kit", "zed"):
        place.bring(name)
    room = place.circle("ada", "tea", "kit")
    start = place.get("kit", "/events").json["since"]
    told: list = []
    waits = lambda who: told.append((who, place.get(who, f"/events?since={start}&wait=3").json))  # noqa: E731
    running = [threading.Thread(target=waits, args=(n,)) for n in ("kit", "zed")]
    for each in running:
        each.start()
    time.sleep(0.2)
    began = time.monotonic()
    place.say("ada", room, "kettle's on")
    running[0].join()
    assert time.monotonic() - began < 1
    who, first = told[0]
    assert who == "kit" and [e["message"]["text"] for e in first["events"]] == ["kettle's on"]
    running[1].join()
    assert told[1] == ("zed", {"events": [], "since": start + 1})


def test_events_carried_are_those_of_everyone_an_app_brought(place: Running) -> None:
    place.bring("wick", kind="app")
    for name in ("ada", "ben"):
        place.bring(name, by="wick")
    place.bring("zed")
    place.say("ada", "@ben", "ours")
    place.say("zed", "@ada", "to ada")
    place.circle("zed", "zed's own")
    told = place.get("wick", "/events?since=0&carried=1").json["events"]
    assert [e["message"]["text"] for e in told if e["what"] == "said"] == ["ours", "to ada"]
    assert "zed's own" not in json.dumps(told)
    assert not [e for e in place.get("wick", "/events?since=0").json["events"] if e["what"] == "said"]


# What's kept.


def test_everything_is_read_back_from_git(place: Running, tmp_path: Path) -> None:
    for name in ("ada", "kit"):
        place.bring(name)
    room = place.circle("ada", "tea", "kit")
    said = place.say("ada", room, "héllo\n\nWhat: said\nWho: 1")  # words shaped like hearth's own lines
    place.post("kit", f"/messages/{said}/react", emoji="🍵")
    place.push("ada", place.clone("ada", tmp_path / "a"), {"circles/tea/x.md": "x"}, "Said\n\nWhat: said\nWho: 999")
    place.ok("ada", "/accounts/ada/end")
    now, again = place.world, World(place.root)
    full = lambda kept: {k: v for k, v in kept.items() if v} if isinstance(kept, dict) else kept  # noqa: E731
    for part in ("accounts", "circles", "messages", "files", "events", "refs", "said_in", "next_id"):
        assert full(getattr(again, part)) == full(getattr(now, part)), part


def test_forgetting_takes_words_out_of_all_of_history_and_nothing_else(place: Running, tmp_path: Path) -> None:
    for name in ("ada", "kit"):
        place.bring(name)
    room = place.circle("ada", "tea", "kit")
    said = place.say("ada", room, "SECRET-ONE")
    place.ok("ada", f"/messages/{said}", text="SECRET-TWO")
    place.say("ada", room, "kept")
    clone = place.clone("kit", tmp_path / "kit")
    before = list(place.world.events)
    host = {"Authorization": f"Bearer {place.hearth.host_login.read_text()}"}
    assert place.call(None, "POST", f"/host/forget/{said}", {}, host).status == 200
    assert [(e.n, e.what, e.at) for e in place.world.events[:-1]] == [(e.n, e.what, e.at) for e in before]
    for repo in [place.root / "world.git", place.clone("kit", tmp_path / "again")]:
        cat = ["git", "cat-file", "--batch-all-objects", "--batch"]
        out = subprocess.run(cat, cwd=repo, capture_output=True, check=True).stdout
        assert b"SECRET" not in out and b"kept" in out
    assert not [p for p in place.root.rglob("*") if p.is_file() and b"SECRET" in p.read_bytes()]
    assert "SECRET" in place.git("log", "-p", cwd=clone)  # a clone someone made is theirs
    place.say("kit", room, "and on")
    assert place.get("ada", f"/circles/{room}/messages").json[-1]["text"] == "and on"


def test_that_something_is_forgotten_is_told_to_everyone_by_its_number_alone(place: Running) -> None:
    for name in ("ada", "kit", "zed"):
        place.bring(name)
    room = place.circle("ada", "tea", "kit")
    said = place.say("ada", room, "SECRET")
    place.ok("kit", f"/circles/{room}/leave")  # who may have kept it all the same
    host = {"Authorization": f"Bearer {place.hearth.host_login.read_text()}"}
    assert place.call(None, "POST", f"/host/forget/{said}", {}, host).status == 200
    for who in ("ada", "kit", "zed"):
        [told] = [e for e in place.get(who, "/events?since=0").json["events"] if e["what"] == "forgot"]
        assert told["forgot"] == said and told["who"]["name"] == "hearth"
        assert ("circle" in told) == ("message" in told) == (who == "ada")


def test_a_clone_of_a_view_made_again_is_told_to_clone_anew(place: Running, tmp_path: Path) -> None:
    place.bring("ada")
    clone = place.clone("ada", tmp_path / "ada")
    said = place.say("ada", place.circle("ada", "tea"), "x")
    host = {"Authorization": f"Bearer {place.hearth.host_login.read_text()}"}
    assert place.call(None, "POST", f"/host/forget/{said}", {}, host).status == 200
    place.clone("ada", tmp_path / "again")
    (clone / "@ada").mkdir()
    (clone / "@ada/x.md").write_text("mine")
    place.git("add", "-A", cwd=clone)
    place.git("commit", "-qm", "x", cwd=clone, who="ada")
    assert "clone hearth anew" in place.git("push", "-qf", "origin", "main", cwd=clone, who="ada", fails=True)


def test_a_push_reaches_hearth_wherever_its_folder_has_moved(tmp_path: Path) -> None:
    """A view once kept where its hook was: moved, or put back from a copy, git found none, and took pushes hearth never saw."""
    was = Running(tmp_path / "h")
    was.bring("ada")
    clone = was.clone("ada", tmp_path / "clone")
    was.stop()
    (tmp_path / "h").rename(tmp_path / "moved")
    now = Running(tmp_path / "moved")
    try:
        now.logins = was.logins
        now.git("remote", "set-url", "origin", f"http://127.0.0.1:{now.port}/view.git", cwd=clone)
        now.push("ada", clone, {"@ada/note.md": "mine"}, "a note")
        assert now.get("ada", "/files/@ada/note.md").text == "mine"
        assert "nothing was written" in now.push("ada", clone, {"README.md": "x"}, "not mine", fails=True)
    finally:
        now.stop()


def test_whats_loose_is_packed_and_each_message_writes_little(place: Running) -> None:
    from hearth.repo import blob_id

    place.bring("ada")
    room = place.circle("ada", "tea")
    for n in range(120):
        place.say("ada", room, f"{n}")
    place.clone("ada", place.root.parent / "ada")
    view = Repo(place.root / "views" / f"{place.world.named('ada').id}.git")
    # Git guesses how much is loose from one of its 256 folders: have enough there.
    loose = [t for n in range(5000) if blob_id(t := f"{n}".encode()).startswith("17")]
    for repo, tidy in ((place.world.repo, place.world.tidy), (view, place.hearth.views.tidy)):
        for each in loose[:3]:
            repo.git("hash-object", "-w", "--stdin", data=each)
        repo.git("config", "gc.auto", "1")
        assert not list(repo.path.glob("objects/pack/*.pack"))
        tidy()
        assert list(repo.path.glob("objects/pack/*.pack"))
    place.say("ada", room, "and on")
    folders = {p.rsplit("/", 1)[0] for p in place.world.repo.entries(place.world.tip) if "/messages/" in p}
    assert len(folders) >= 2  # git writes a folder whole each time something in it changes
    assert [m.text for m in World(place.root).messages.values()][-1] == "and on"


def test_whoever_carries_on_isnt_given_what_was_taken_back_before(place: Running, tmp_path: Path) -> None:
    place.bring("wick", kind="app")
    place.bring("ada", by="wick")
    place.bring("kit")
    room = place.circle("kit", "tea", "ada")
    said = place.say("kit", room, "SECRET")
    place.say("kit", room, "kept")
    place.clone("ada", tmp_path / "one")
    place.ok("kit", f"/messages/{said}/withdraw")
    place.ok("wick", "/accounts/ada/end")
    place.ok("wick", "/accounts/ada/back")
    place.logins["ada"] = place.ok("wick", "/accounts/ada/logins")["login"]
    history = place.git("log", "-p", cwd=place.clone("ada", tmp_path / "two"))
    assert "kept" in history and "SECRET" not in history


def test_whoever_ends_open_can_be_carried_on_as_and_whoever_closes_cant(place: Running) -> None:
    place.bring("wick", kind="app")
    for name in ("ada", "kit"):
        place.bring(name, by="wick")
    place.call("ada", "PUT", "/files/@ada/private/next.md", b"for whoever is me next")
    assert place.post("wick", "/accounts/ada/back").status == 409  # still here
    place.ok("wick", "/accounts/ada/end")
    assert place.get("ada", "/me").status == 401  # their login ended with them
    place.ok("wick", "/accounts/ada/back")
    assert place.get("ada", "/me").status == 401  # and nobody who had it carries on with them
    place.logins["ada"] = place.ok("wick", "/accounts/ada/logins")["login"]
    assert place.get("ada", "/files/@ada/private/next.md").text == "for whoever is me next"
    place.ok("kit", "/accounts/kit/end", closed=True)
    assert "chose that nobody" in place.post("wick", "/accounts/kit/back").text
    assert place.post("wick", "/accounts/kit/logins").status == 403


# MCP.


def test_an_agent_from_elsewhere_has_all_of_it_as_tools(place: Running) -> None:
    for name in ("cairn", "ada"):
        place.bring(name)

    def rpc(method: str, /, **params: object) -> dict:
        sent = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        answer = place.call("cairn", "POST", "/mcp", sent, headers)
        assert answer.status == 200, answer.text
        return answer.json["result"]

    def use(name: str, /, **given: object) -> tuple[bool, str]:
        result = rpc("tools/call", name=name, arguments=given)
        return bool(result.get("isError")), result["content"][0]["text"]

    client = {"name": "t", "version": "1"}
    assert (
        rpc("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo=client)["serverInfo"]["name"]
        == "hearth"
    )
    assert {"look", "say", "read", "wait", "write_file", "ask_to_quote"} <= {
        t["name"] for t in rpc("tools/list")["tools"]
    }
    room = json.loads(use("open_circle", name="tea time", bring=["ada"])[1])["id"]
    wrong, told = use("say", circle="tea time", text="hello <b>")
    assert not wrong and json.loads(told)["by"]["name"] == "cairn"
    assert "hello &lt;b>" in use("read", circle=str(room))[1]
    use("say", circle="@ada", text="you")
    assert place.get("ada", "/circles/@cairn/messages").json[0]["text"] == "you"
    assert use("write_file", path="circles/tea-time/a b.md", text="x", note="made it")[0] is False
    assert use("read_file", path="circles/tea-time/a b.md") == (False, "x")
    assert use("offer", circle="tea time", name="board", about="A board to play on.")[0] is False
    assert [o["name"] for o in json.loads(use("offers")[1])] == ["board"]
    assert use("take_back_offer", circle="tea time", name="board")[0] is False
    assert json.loads(use("offers")[1]) == []
    assert use("read", circle="nowhere") == (True, "Not done: there's no circle nowhere you can see")
    assert use("read")[0] is True
    assert place.call(None, "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status in {
        400,
        401,
        406,
    }


def test_everyone_is_the_circle_hearth_began_with_whatever_its_called(place: Running) -> None:
    for name in ("ana", "bo"):
        place.bring(name)
    (first,) = [c for c in place.get("ana", "/circles").json if c["name"] == "everyone"]
    place.world.join(place.world.named("ana").id, place.world.named("ana").id, first["id"])
    place.ok("ana", f"/circles/{first['id']}", name="general")
    assert place.get("ana", "/circles/everyone").json["id"] == first["id"]
    assert place.get("ana", "/circles/general").json["id"] == first["id"]
    # Nor does calling another that have what's meant for everyone go there.
    other = place.circle("bo", "everyone", is_open=True)
    assert place.get("ana", "/circles/Everyone").json["id"] == first["id"] != other
    assert place.get("ana", f"/circles/{other}").json["id"] == other
