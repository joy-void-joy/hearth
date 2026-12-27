"""Nobody's view holds anything they may not see: not a file, a commit's words, or an object git keeps.

Everything said, made or written of a change carries a mark (`⟦…⟧`), and what
each account may see is worked out here from the world's own files, by the rules
as `hearth.world` says them, apart from the code that makes the views.
"""

from __future__ import annotations

import json
import random
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest
from running import Running

from hearth.views import Views

MARK = re.compile(r"⟦([^⟧]+)⟧")
HAPPENS = [
    *("open", "say", "say", "say", "pair", "leave", "join", "bring", "blind"),
    *("quote", "quote", "agree", "withdraw", "edit", "file", "file", "unfile", "rename", "call", "fetch", "fetch"),
    *("elsewhere", "elsewhere", "share", "take back", "offer", "offer", "unoffer", "word", "ask for words"),
]


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Running]:
    made = Running(tmp_path / "h")
    yield made
    made.stop()


def world_of(place: Running) -> dict[str, str]:
    """The world's files as git has them now."""
    repo = place.root / "world.git"
    names = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "-z", "main"], cwd=repo, capture_output=True, check=True
    )
    found = {}
    for name in names.stdout.decode().split("\0"):
        if name:
            show = subprocess.run(["git", "show", f"main:{name}"], cwd=repo, capture_output=True, check=True)
            found[name] = show.stdout.decode()
    return found


def may_see(place: Running, who: int) -> set[str]:
    """The marks someone may read now, from the world's files and the rules."""
    files = world_of(place)
    accounts = {int(p.split("/")[1]): json.loads(t) for p, t in files.items() if p.endswith("/account.json")}
    kinds = {id_: a["kind"] for id_, a in accounts.items()}
    circles = {int(p.split("/")[1]): json.loads(t) for p, t in files.items() if p.endswith("/circle.json")}
    said = {int(Path(p).stem): json.loads(t) for p, t in files.items() if re.match(r"circles/\d+/messages/", p)}

    def in_sight(circle: int) -> bool:
        return circles[circle]["open"] or str(who) in circles[circle]["members"]

    def reads(message: dict) -> bool:
        if not in_sight(message["circle"]) or message["withdrawn"]:
            return False
        since = circles[message["circle"]]["blind"].get(str(who))
        return since is None or message["by"] == who or (message["id"] > since and kinds[message["by"]] == "person")

    seen: set[str] = set()
    for message in filter(reads, said.values()):
        seen |= set(MARK.findall(message["text"]))
        for quoted in re.findall(r'<quote message="(\d+)"/>', message["text"]):
            source = said[int(quoted)]
            whose = circles[source["circle"]]["whose"] if source["had_in"] else source["by"]
            shown = whose == message["by"] or message["circle"] in source["may_quote"]
            blind = any(str(who) in circles[m["circle"]]["blind"] for m in (message, source))
            shown = shown and (message["by"] == who or not blind)
            if not source["withdrawn"] and (shown or reads(source)):
                seen |= set(MARK.findall(source["text"]))
    for path, text in files.items():
        top, id_, rest = path.split("/", 2)
        if not rest.startswith("files/"):
            continue
        circle = circles.get(int(id_)) if top == "circles" else None
        if int(id_) == who if circle is None else in_sight(int(id_)) and str(who) not in circle["blind"]:
            seen |= set(MARK.findall(text)) | set(MARK.findall(rest))
    for name in ("name", "about"):
        seen |= {m for id_, c in circles.items() if in_sight(id_) for m in MARK.findall(c[name])}
    # What's offered, where they see what's made, by whoever's there still.
    for id_, circle in circles.items():
        if not in_sight(id_) or str(who) in circle["blind"]:
            continue
        for offered in circle.get("offers", {}).values():
            if str(offered["by"]) in circle["members"] and not accounts[offered["by"]]["ended"]:
                seen |= set(
                    MARK.findall(
                        json.dumps([offered["about"], offered["folder"], offered["command"]], ensure_ascii=False)
                    )
                )
    return seen


def words_for(place: Running, who: int) -> set[str]:
    """The marks in the words things of someone's own had for them, from the world's history: theirs alone to read."""
    log = subprocess.run(
        ["git", "log", "--format=%B%x00", "main"], cwd=place.root / "world.git", capture_output=True, check=True
    ).stdout.decode()
    found: set[str] = set()
    for said in log.split("\0"):
        note, _, own = said.strip().rpartition("\n\n")
        if "What: word" in own.split("\n") and f"Whom: {who}" in own.split("\n"):
            found |= set(MARK.findall(note))
    return found


def held(clone: Path, *, history: bool) -> set[str]:
    """The marks in a clone: in its files, or in every object git has, commits' words and files' names included."""
    if not history:
        texts = [
            p.read_text() + str(p.relative_to(clone)) for p in clone.rglob("*") if p.is_file() and ".git" not in p.parts
        ]
        return {m for t in texts for m in MARK.findall(t)}
    out = subprocess.run(
        ["git", "cat-file", "--batch-all-objects", "--batch", "--unordered"], cwd=clone, capture_output=True, check=True
    )
    return set(MARK.findall(out.stdout.decode(errors="replace")))


def everything_api(place: Running, who: str) -> set[str]:
    """The marks in all that the API tells someone."""
    texts = [place.get(who, p).text for p in ("/me", "/accounts", "/circles", "/events?since=0", "/offers")]
    for circle in place.get(who, "/circles").json:
        texts.append(place.get(who, f"/circles/{circle['id']}/messages?last=1000").text)
        texts.append(place.get(who, f"/circles/{circle['id']}/messages?last=1000&text=1").text)
    texts += [place.get(who, f"/messages/{n}").text for n in range(1, place.world.next_id)]
    plain = json.dumps([json.loads(t) if t[:1] in "[{" else t for t in texts], ensure_ascii=False)
    return set(MARK.findall(plain))


def test_each_view_holds_what_its_account_may_see_and_nothing_else(place: Running, tmp_path: Path) -> None:
    wick = place.bring("wick", kind="app")
    ids = {"wick": wick, "ben": place.bring("ben", kind="person"), "ana": place.bring("ana", kind="person")}
    ids |= {n: place.bring(n, by="wick") for n in ("ada", "kit", "zed")}
    garden = place.circle("ben", "garden ⟦garden⟧", is_open=True)
    side = place.circle("ada", "side ⟦side⟧", "ana")
    place.say("ben", garden, "⟦g1⟧ hello")
    secret = place.say("ana", side, "⟦s1⟧ between us")
    place.say("ada", "@kit", "⟦p1⟧ just you")
    mine = place.say("ada", side, "⟦s2⟧ mine to repeat")
    place.say("ada", garden, f'⟦g2⟧ I said: <quote message="{mine}"/>')  # one's own words go anywhere
    assert place.post("ada", f"/circles/{garden}/messages", text=f'<quote message="{secret}"/>').status == 403
    place.ok("ada", f"/messages/{secret}/ask_to_quote", circle=garden)
    place.ok("ana", f"/messages/{secret}/let_quote", circle=garden, yes=True)
    place.say("ada", garden, f'⟦g3⟧ Ana: <quote message="{secret}"/>')
    place.ok("wick", f"/circles/{garden}/bring", who="zed", blind=True)
    place.say("kit", garden, "⟦g4⟧ what an agent says")
    place.say("ben", garden, "⟦g5⟧ what a person says")
    place.ok("kit", f"/messages/{place.say('kit', garden, '⟦g6⟧ never mind')}/withdraw", why="no")

    # Quoted from where anyone could read it, which then closed: whoever wasn't there reads it nowhere.
    lobby = place.circle("wick", "lobby", "ada", "ana", is_open=True)
    duo = place.circle("ada", "duo", "ana")
    place.say("ada", duo, f'⟦d1⟧ <quote message="{place.say("ana", lobby, "⟦s3⟧ for those here")}"/>')
    place.ok("wick", f"/circles/{lobby}", open=False)
    assert "s3" in may_see(place, ids["ana"])
    place.ok("ada", f"/circles/{duo}/bring", who="kit")

    # Offered where only some see what's made: in a closed circle, and in an open one that zed is blind in.
    place.call("ana", "PUT", quote("/files/circles/side-side/tool ⟦side-folder⟧/run.py"), b"print('hi')")
    place.ok(
        "ana",
        f"/circles/{side}/offers",
        name="tool",
        about="⟦side-offer⟧",
        folder="tool ⟦side-folder⟧",
        command=["python", "run.py", "⟦side-command⟧"],
    )
    place.ok("ben", f"/circles/{garden}/offers", name="board", about="⟦garden-offer⟧")
    place.ok("kit", f"/circles/{garden}/join")
    place.ok("kit", f"/circles/{garden}/offers", name="gone", about="⟦kit-gone⟧")
    place.ok("kit", f"/circles/{garden}/leave")  # what they offered goes as they do
    place.ok("ada", "/me/word", **{"from": "build"}, text="⟦ada-word⟧ done")
    place.ok("wick", "/me/word?as=kit", **{"from": "thaw"}, text="⟦kit-word⟧ your turn")
    # And from what someone else serves, as ana asked.
    place.ok("ana", "/me/heeding", words_from=[{"in": str(garden), "name": "board"}])
    place.ok("ben", f"/circles/{garden}/offers/board/word", to="ana", text="⟦ana-word⟧ your move")
    assert place.post("ben", f"/circles/{garden}/offers/board/word", to="ada", text="⟦no-word⟧").status == 403
    assert "side-offer" not in may_see(place, ids["ben"]) and "garden-offer" in may_see(place, ids["ben"])
    assert "garden-offer" not in may_see(place, ids["zed"]) and "kit-gone" not in may_see(place, ids["ben"])

    clones = {who: place.clone(who, tmp_path / "clones" / who) for who in ids}
    for who, files in {
        "ada": {"@ada/notes.md": "⟦ada-notes⟧", "@ada/private/p.md": "⟦ada-private⟧"},
        "ben": {"circles/garden-garden/plan ⟦name⟧.md": "⟦plan⟧"},
    }.items():
        place.push(who, clones[who], files, f"⟦{who}-commit⟧")
    pull = lambda who: place.git("pull", "-q", "--rebase", "origin", "main", cwd=clones[who], who=who)  # noqa: E731
    pull("ada")
    place.push("ada", clones["ada"], {"circles/side-side/x.md": "⟦side-file⟧"}, "⟦side-commit⟧")
    # One commit across two folders: what it says is neither's.
    place.push(
        "ada",
        clones["ada"],
        {"circles/side-side/y.md": "⟦side-y⟧", "circles/garden-garden/y.md": "⟦garden-y⟧"},
        "⟦both-commit⟧",
    )

    for who, id_ in ids.items():
        pull(who)
        allowed = may_see(place, id_)
        assert held(clones[who], history=False) == allowed, who
        fresh = place.clone(who, tmp_path / "fresh" / who)
        assert held(fresh, history=False) == allowed, who
        # What a commit says, in the history of a folder they see; and what they wrote themselves.
        commits = {"ben-commit"} if who != "zed" else set()
        commits |= {"side-commit"} if who in {"ada", "ana"} else set()
        commits |= {"ada-commit", "both-commit"} if who == "ada" else set()
        assert held(clones[who], history=True) - allowed <= commits, who
        words = words_for(place, id_)
        api = everything_api(place, who)
        assert api - allowed - words <= commits, who
        assert words <= api, who
        assert not {w for other in ids.values() if other != id_ for w in words_for(place, other)} & api, who
    assert {"s1", "g4", "plan"} & may_see(place, ids["zed"]) == set()
    assert "s1" in may_see(place, ids["kit"]) and "s2" in may_see(place, ids["ben"])
    assert "d1" in may_see(place, ids["kit"]) and "s3" not in may_see(place, ids["kit"])
    assert words_for(place, ids["ada"]) == {"ada-word"} and words_for(place, ids["kit"]) == {"kit-word"}
    assert words_for(place, ids["ana"]) == {"ana-word"} and words_for(place, ids["ben"]) == set()

    place.say("zed", garden, "⟦z1⟧ my own take")
    pull("zed")
    assert {"g1", "g4", "plan", "garden-offer"} <= held(clones["zed"], history=False) == may_see(place, ids["zed"])


@pytest.mark.parametrize("seed", range(6))
def test_whatever_happens_no_view_holds_more_than_it_may(place: Running, tmp_path: Path, seed: int) -> None:
    """Things happen at random, views fetched in between: at each fetch, a view's files are what's allowed then, and
    its history holds only what was allowed at one of its fetches, or what others did between two where it was."""
    dice = random.Random(seed)
    place.bring("wick", kind="app")
    names = ["ben", "ana", "ada", "kit"]
    ids = {n: place.bring(n, by="wick", kind="person" if n in {"ben", "ana"} else "agent") for n in names}
    ever: dict[str, set[str]] = {n: set() for n in names}
    clones: dict[str, Path] = {}
    circles: list[int] = []
    count = iter(range(10_000))
    for _ in range(45):
        who, other = dice.sample(names, 2)
        mark = f"⟦{next(count)}⟧"
        circle = dice.choice(circles) if circles else 0
        match dice.choice(HAPPENS):
            case "open":
                name = dice.choice(["tea", "Tea", f"tea {mark}"])  # names that clash as folders
                answer = place.post(who, "/circles", name=name, open=dice.random() < 0.4)
                circles.append(answer.json["id"])
            case "say":
                place.post(who, f"/circles/{circle}/messages", text=mark)
            case "pair":
                place.say(who, f"@{other}", mark)
            case "leave" | "join" as what:
                place.post(who, f"/circles/{circle}/{what}")
            case "bring":
                place.post(who, f"/circles/{circle}/bring", who=other)
            case "blind":
                place.post("wick", f"/circles/{circle}/bring?as={who}", who=other, blind=True)
            case "quote":
                id_ = dice.randrange(1, place.world.next_id)
                place.post(who, f"/messages/{id_}/ask_to_quote", circle=str(circle))
                place.post(who, f"/circles/{circle}/messages", text=f'{mark} <quote message="{id_}"/>')
            case "agree":
                for event in [e for e in place.world.events if e.what == "may_quote"][-3:]:
                    author = next((n for n, i in ids.items() if i == event.whom), who)
                    place.post(
                        author, f"/messages/{event.message}/let_quote", circle=event.circle, yes=dice.random() < 0.7
                    )
            case "withdraw" | "edit" as what:
                id_ = dice.randrange(1, place.world.next_id)
                more = {"text": mark} if what == "edit" else {}
                place.post(who, f"/messages/{id_}{'/withdraw' if what == 'withdraw' else ''}", **more)
            case "rename":
                place.post(who, f"/circles/{circle}", name=dice.choice(["tea", "cake"]))
            case "elsewhere":
                turns = [{"who": w, "text": f"⟦{next(count)}⟧"} for w in ("person", "agent", "person")]
                answer = place.post(who, "/conversations", turns=turns, title=f"had {mark}", whose=who)
                circles.append(answer.json["circle"]["id"])
            case "share":
                mine = [c.id for c in place.world.circles.values() if c.whose == ids[who]] or [circle]
                place.post(who, f"/circles/{dice.choice(mine)}/bring", who=other)
            case "take back":
                place.post(who, f"/circles/{circle}/take_back")
            case "offer":
                folder = (place.get(who, f"/circles/{circle}").json or {}).get("folder")
                if folder and dice.random() < 0.5:
                    place.call(who, "PUT", quote(f"/files/{folder}/srv {mark}/run.py"), b"pass")
                    sent = {"folder": f"srv {mark}", "command": ["python", "run.py", mark]}
                else:
                    sent = {}
                place.post(who, f"/circles/{circle}/offers", name=dice.choice(["tool", "board"]), about=mark, **sent)
            case "unoffer":
                place.call(who, "DELETE", f"/circles/{circle}/offers/{dice.choice(['tool', 'board'])}")
            case "word":
                place.post(who, "/me/word", **{"from": "build"}, text=mark)
            case "ask for words":
                place.post(who, "/me/heeding", words_from=[{"in": str(circle), "name": "board"}])
                place.post(other, f"/circles/{circle}/offers/board/word", to=who, text=f"⟦{next(count)}⟧")
            case "call":
                place.post(who, "/me", name=f"{who}{next(count)}")
                place.post(who, f"/messages/{dice.randrange(1, place.world.next_id)}/react", emoji="🍵")
            case "file" | "unfile" as what:
                tree = place.get(who, "/files/").json
                folders = sorted({p.rsplit("/", 1)[0] for p in tree if p.endswith("README.md") and "/" in p})
                folder = dice.choice([*folders, f"@{place.world.accounts[ids[who]].name}"])
                if what == "file":
                    place.call(
                        who, "PUT", f"/files/{folder}/{dice.choice('abc')}.md?note=n{next(count)}", mark.encode()
                    )
                else:
                    place.call(who, "DELETE", f"/files/{folder}/a.md")
            case _:
                before = place.world.events
                since = json.loads((place.root / "views" / f"{ids[who]}.json").read_text())["n"] if who in clones else 0
                if who in clones:
                    place.git("pull", "-q", "origin", "main", cwd=clones[who], who=who)
                else:
                    clones[who] = place.clone(who, tmp_path / who)
                allowed = may_see(place, ids[who])
                assert held(clones[who], history=False) == allowed
                # What hearth holds ready of a view is what it would write now.
                kept, anew = place.hearth.views, Views(place.world, place.root / "hooks")
                assert kept.tree(ids[who]) == anew.tree(ids[who])
                # Files others changed meanwhile, in folders this account sees now.
                between = {
                    m
                    for e in before[since:]
                    if e.what == "files" and place.world.sees_files(ids[who], e.scope)
                    for m in MARK.findall(
                        subprocess.run(
                            ["git", "show", e.commit], cwd=place.root / "world.git", capture_output=True, check=True
                        ).stdout.decode()
                    )
                }
                ever[who] |= allowed | between
                assert held(clones[who], history=True) <= ever[who]
    assert clones


def test_a_circle_is_never_told_of_to_whoever_isnt_in_it(place: Running) -> None:
    for name in ("ada", "kit", "zed"):
        place.bring(name)
    side = place.circle("ada", "side", "kit")
    no, never = place.get("zed", f"/circles/{side}"), place.get("zed", "/circles/99999")
    assert no.status == never.status == 404
    assert no.text.replace(str(side), "N") == never.text.replace("99999", "N")
    asked, nothing = place.post("zed", "/circles/side/ask"), place.post("zed", "/circles/nowhere/ask")
    assert (asked.status, asked.text) == (nothing.status, nothing.text)
    told = place.get("kit", "/events?since=0").json["events"]
    assert [e["who"]["name"] for e in told if e["what"] == "asked"] == ["zed"]
    told = place.get("zed", "/events?since=0").json["events"]
    assert not [e for e in told if (e.get("circle") or {}).get("id") == side]  # nor by its number, or who's in it
    other = place.circle("zed", "side", is_open=True)  # nor does taking its name say there's one
    assert "circles/side/README.md" in place.get("zed", "/files/").json
    assert place.get("zed", "/circles/side").json["id"] == other


def test_two_circles_of_one_name_never_trade_folders_under_a_push(place: Running, tmp_path: Path) -> None:
    """Someone pushes to `circles/tea/` as they fetched it. An open circle takes that name meanwhile: what they pushed
    goes where they meant it, never where that name leads now."""
    for name in ("ada", "kit", "zed"):
        place.bring(name)
    closed = place.circle("ada", "tea", "kit")
    clone = place.clone("ada", tmp_path / "ada")
    place.ok("ada", f"/circles/{closed}", name="coffee")
    opened = place.circle("zed", "tea", is_open=True)
    place.push("ada", clone, {"circles/tea/x.md": "for kit"}, "x")
    assert place.get("kit", "/files/circles/coffee/x.md").text == "for kit"
    assert "circles/tea/x.md" not in place.get("zed", "/files/").json
    assert opened != closed


def test_views_share_no_objects(place: Running, tmp_path: Path) -> None:
    for name in ("ada", "zed"):
        place.bring(name)
        place.clone(name, tmp_path / name)
    place.call("ada", "PUT", "/files/@ada/private/x.md", b"mine alone")
    place.clone("ada", tmp_path / "again")
    blob = place.world.files[("account", place.world.named("ada").id)]["private/x.md"][1]
    has = lambda who: place.root / "views" / f"{place.world.named(who).id}.git"  # noqa: E731
    look = lambda who: subprocess.run(["git", "cat-file", "-e", blob], cwd=has(who), capture_output=True).returncode  # noqa: E731, PLW1510
    assert look("ada") == 0 and look("zed") != 0
    assert not list((place.root / "views").glob("*.git/objects/info/alternates"))
    # Asked for by its id, it isn't given.
    fetch = place.git("fetch", "origin", blob, cwd=tmp_path / "zed", who="zed", fails=True)
    assert "not our ref" in fetch or "bad object" in fetch.lower() or "remote error" in fetch
