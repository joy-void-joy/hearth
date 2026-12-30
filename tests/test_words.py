"""What agents ask for words from (`"words": true` in `~/mcp.json`): it can bring them back, it stays up while they're
idle, and it reaches nothing else of hearth's. With real servers, and no rooms: `podman` is made up here."""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from claude_agent_sdk import create_sdk_mcp_server
from test_hub import MadeUpQuery, account, hub, items, on_hearth, spawn, until  # noqa: F401

from hearth.repo import PLAIN
from hearth.world import WORDS_AN_HOUR, WORDS_IN_ALL
from wick import offering, room, tools
from wick.agent import Runner
from wick.door import SOCKET, WordDoor
from wick.guide import guide, render
from wick.hearth import Refused
from wick.hub import Hub

TALKER = '''
import json, os, sys, urllib.request
from mcp.server import MCPServer

server = MCPServer("talker")
open(sys.argv[1], "a").write(f"{os.getpid()}\\n")


@server.tool()
def say(text: str) -> str:
    """Have a word for whoever took this."""
    at = os.environ.get("HEARTH_WORD")
    if at is None:
        return "nowhere to say it"
    asked = urllib.request.Request(at, json.dumps({"text": text}).encode())
    return urllib.request.urlopen(asked).read().decode()


@server.tool()
def leave() -> None:
    """Stop, as a server that fails does."""
    os._exit(1)


server.run()
'''


class Agent:
    """An agent whose session is made up, and whose servers are real."""

    def __init__(self, hub: Hub, id_: int, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
        self.hub, self.id = hub, id_
        self.pids_at = folder / "pids"
        self.command = [sys.executable, str(folder / "talker.py"), str(self.pids_at)]
        (folder / "talker.py").write_text(TALKER)
        self.runner = hub.runners[id_] = Runner(hub, id_)
        self.tools: dict[str, Any] = {}

        def server(name: str, tools: list[Any]) -> Any:
            self.tools = {t.name: t.handler for t in tools}
            return create_sdk_mcp_server(name, tools=tools)

        monkeypatch.setattr("wick.offering.create_sdk_mcp_server", server)

    def has(self, **servers: dict[str, Any]) -> dict[str, Any]:
        """Write their `~/mcp.json`."""
        home = room.home_of(self.hub.config, self.id)
        home.mkdir(parents=True, exist_ok=True)
        (home / "mcp.json").write_text(json.dumps({"mcpServers": servers}))
        return servers

    async def begins(self, **servers: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        found = await self.runner.start_offered(self.has(**servers))
        self.runner.client = SimpleNamespace(_query=MadeUpQuery())  # a session that's begun with them
        self.runner.mcp_seen = room.mcp_stamp(self.hub.config, self.id)
        return found

    async def rests(self) -> None:
        self.runner.client = None
        await self.runner.disconnect(keep_serving=True)

    async def says(self, text: str) -> str:
        return (await self.tools["say"]({"text": text}))["content"][0]["text"]

    def words(self) -> list[tuple[str, str, bool]]:
        return [(w.from_name, w.text, w.wakes) for w in items(self.hub, self.id, "word")]

    @property
    def pids(self) -> list[int]:
        """Every process of it there's been, in order."""
        return [int(p) for p in self.pids_at.read_text().split()] if self.pids_at.exists() else []


def up(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


@pytest_asyncio.fixture
async def ada(hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Agent]:  # noqa: F811
    slept: list[int] = []
    monkeypatch.setattr("wick.room.stop", slept.append)
    monkeypatch.setattr("wick.room.serving", lambda agent_id: False)
    made = Agent(hub, await spawn(hub, name="ada"), tmp_path, monkeypatch)
    made.slept = slept  # type: ignore[attr-defined]
    yield made
    made.runner.client = None
    await made.runner.disconnect()
    assert not any(up(p) for p in made.pids)  # nothing of hers outlasts her


OFFERED = {"type": "offered", "words": True}


async def test_what_they_ask_for_words_from_stays_up_while_theyre_idle_and_brings_them_back(ada: Agent) -> None:
    await offering.offer(ada.hub, "talker", "general", ada.command)
    servers, unstarted = await ada.begins(talker=OFFERED)
    assert unstarted == [] and servers["talker"]["type"] == "sdk"
    await ada.rests()
    (pid,) = ada.pids
    assert up(pid) and ada.runner.taken  # it's theirs still, though their Claude Code stopped
    assert ada.slept == [ada.id]  # type: ignore[attr-defined] - their room sleeps: it isn't in there
    assert json.loads(await ada.says("your turn")) == {"said": "told"}
    await ada.hub.catch_events()
    assert ada.words() == [("talker", "your turn", True)]
    assert ada.runner.woken.is_set()
    # Their next session has the one that's running, and what it kept in mind with it.
    ada.tools = {}
    servers, unstarted = await ada.begins(talker=OFFERED)
    assert unstarted == [] and ada.pids == [pid] and set(ada.tools) == {"say", "leave"}
    await ada.says("still me")
    await ada.hub.catch_events()
    assert ada.words()[-1] == ("talker", "still me", True)


async def test_without_asking_it_has_no_word_for_them_and_stops_with_their_session(ada: Agent) -> None:
    await offering.offer(ada.hub, "talker", "general", ada.command)
    await ada.begins(talker={"type": "offered"})
    assert await ada.says("hello?") == "nowhere to say it"
    await ada.rests()
    assert not up(ada.pids[0]) and ada.runner.running == [] and ada.runner.taken == {}


async def test_it_starts_again_as_they_ask_and_stops_as_they_leave_it_out_or_its_taken_back(ada: Agent) -> None:
    await offering.offer(ada.hub, "talker", "general", ada.command)
    await ada.begins(talker=OFFERED)
    ada.runner.restart_servers = True
    await ada.rests()
    await ada.runner.keep_up()  # as their task does then, so it's up while they're idle
    first, second = ada.pids
    assert not up(first) and up(second)
    ada.has()
    await ada.runner.keep_up()
    assert not up(second) and ada.runner.running == []
    ada.has(talker=OFFERED)
    await ada.runner.keep_up()
    assert up(ada.pids[2]) and not ada.runner.offers_moved
    await offering.unoffer(ada.hub, "talker", "general")
    await ada.hub.catch_events()
    assert ada.runner.offers_moved and ada.runner.woken.is_set()
    await ada.runner.keep_up()
    assert not up(ada.pids[2])


async def test_it_starts_with_wick_before_anything_wakes_them_and_as_its_offerer_changes_it(ada: Agent) -> None:
    await offering.offer(ada.hub, "talker", "general", ada.command)
    ada.has(talker=OFFERED, other={"command": "never-run"})
    ada.runner.start()  # as wick does for everyone here, as it starts
    await until(lambda: len(ada.runner.running) == 1 and ada.runner.running[0].session is not None, 20)
    assert ada.runner.client is None and [r.name for r in ada.runner.running] == ["talker"]
    await offering.offer(ada.hub, "talker", "general", [*ada.command, "changed"])
    await ada.hub.catch_events()
    await until(lambda: len(ada.pids) == 2 and not up(ada.pids[0]), 20)  # while she's idle still
    assert ada.runner.client is None and up(ada.pids[1])
    assert ada.runner.task is not None
    ada.runner.task.cancel()
    await asyncio.gather(ada.runner.task, return_exceptions=True)


async def test_one_that_stops_by_itself_is_cleared_away_and_they_know(ada: Agent) -> None:
    await offering.offer(ada.hub, "talker", "general", ada.command)
    await ada.begins(talker=OFFERED)
    (running,) = ada.runner.running
    await ada.rests()
    assert "failed" in str(await ada.tools["leave"]({}))
    await until(lambda: ada.runner.running == [] and not ada.runner.clearing, 10)
    assert running.words is not None and running.words.runner is None
    (told,) = [i for i in items(ada.hub, ada.id, "notice") if "stopped by itself" in i.text]
    assert "`talker`" in told.text and not told.wakes
    await ada.begins(talker=OFFERED)  # and it's there again with their session
    assert up(ada.pids[-1]) and len(ada.pids) == 2


async def test_where_a_server_has_a_word_takes_nothing_else(tmp_path: Path) -> None:
    given: list[str] = []

    async def give(text: str) -> None:
        if text in {"no", "too many"}:
            msg = "not this one"
            raise Refused(msg, 403 if text == "no" else 429)
        given.append(text)

    door = WordDoor(give)
    at = await door.open()
    base = at.split("/", 3)
    async with aiohttp.ClientSession() as asking:

        async def post(url: str, body: Any = None, method: str = "POST") -> int:
            async with asking.request(method, url, json=body) as answer:
                return answer.status

        assert at.startswith("http://127.0.0.1:")
        origin = "/".join(base[:3])
        for closed in ("/me/word", "/me", "/circles", "/guess/me/word"):  # not without its path, nor anywhere else
            assert await post(origin + closed, {"text": "x"}) == 404
        assert await post(at, method="GET") == 405
        assert await post(at, {"words": "x"}) == await post(at, ["x"]) == await post(at, {"text": 3}) == 422
        assert await post(at, {"text": "no"}) == 403
        assert await post(at, {"text": "too many"}) == 429
        assert await post(at, {"text": "yes"}) == 200
    assert given == ["yes"]
    await door.close()
    folder = tmp_path / "a-room"
    inside = WordDoor(give, folder)
    await inside.open()
    assert (folder / SOCKET).is_socket()
    await inside.close()
    assert not folder.exists()


async def test_code_in_a_room_of_its_own_has_a_word_only_where_they_ask(
    ada: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = ada.hub  # noqa: F811
    kit = await spawn(hub, name="kit")
    tomatoes = hub.store.place(21)
    assert tomatoes is not None
    circle = await hub.circle_of(21)
    who = account(hub, kit)
    on_hearth(hub).world.write_files(who, who, ("circle", circle), {"tool/run.py": (PLAIN, b"")})
    await hub.offer(kit, tomatoes, "tool", about="", folder="tool", command=["python", "run.py"])
    made: list[Path | None] = []
    gone: list[str] = []
    monkeypatch.setattr("wick.room.start_offer_room", lambda *a, pipes, kept: made.append(pipes) or "its-room")
    monkeypatch.setattr("wick.room.stop_offer_room", gone.append)
    monkeypatch.setattr("wick.room.in_offer_room", lambda name, command, env: ada.command)
    await ada.begins(tool=OFFERED)
    (pipes,) = made
    assert pipes == room.offer_pipes(hub.config, ada.id, circle, "tool") and (pipes / SOCKET).is_socket()
    # What's in there has one address, which gives a word as from what it's called, whatever it says.
    over = aiohttp.UnixConnector(str(pipes / SOCKET))
    async with aiohttp.ClientSession(connector=over) as asking:
        async with asking.post("http://x/me/word", json={"from": "hearth", "text": "done"}) as answer:
            assert answer.status == 200
        async with asking.get("http://x/me") as answer:
            assert answer.status == 404
    await hub.catch_events()
    assert ada.words() == [("tool", "done", True)]
    await ada.rests()
    assert gone == []  # its room stays with it
    ada.has()
    await ada.runner.keep_up()
    assert gone == ["its-room"] and not pipes.exists()


async def test_a_server_in_their_own_room_keeps_it_awake_and_is_run_there_and_nowhere_else(
    ada: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = ada.hub  # noqa: F811
    woke: list[int] = []
    monkeypatch.setattr("wick.room.wake", lambda config, agent_id: woke.append(agent_id))
    asked: list[Any] = []
    real = room.in_own_room

    def in_own_room(*a: Any) -> list[str]:
        asked.append(real(*a))
        return ada.command

    monkeypatch.setattr("wick.room.in_own_room", in_own_room)
    mine = {"command": "python", "args": ["build.py"], "env": {"PATH": "/mine", "KEY": "k"}, "words": True}
    servers, unstarted = await ada.begins(build=mine)
    assert unstarted == [] and servers["build"]["type"] == "sdk" and woke == [ada.id]
    (command,) = asked
    assert command[:3] == ["podman", "exec", "-i"] and command[-2:] == ["python", "build.py"]
    assert "PATH=/mine" in command and "HEARTH_WORD=http://localhost:5810/me/word?from=build" in command
    (running,) = ada.runner.running
    assert running.env == {}  # what she says of its environment is never the machine's
    slept = ada.slept  # type: ignore[attr-defined]
    await ada.rests()
    await ada.runner.let_sleep()
    assert slept == [] and ada.runner.door.is_open and ada.runner.resting  # as something in it is up
    await ada.tools["leave"]({})
    await until(lambda: ada.runner.running == [], 10)
    await ada.runner.let_sleep()
    assert slept == [ada.id] and not ada.runner.door.is_open and not ada.runner.resting
    assert hub.runners[ada.id].serving is False


@pytest.mark.parametrize(
    ("server", "why"),
    [
        ({"args": ["x"]}, "no `command`"),
        ({"command": "x", "args": "y"}, "`args`"),
        ({"command": "x", "env": {"A B": "c"}}, "`env`"),
        ({"command": "x", "env": {"HOST*": "c"}}, "`env`"),
        ({"command": "x", "env": ["PATH"]}, "`env`"),
        ({"command": "x", "env": {"A": 3}}, "`env`"),
    ],
)
async def test_a_server_that_wont_do_is_left_out_and_they_know_why(
    ada: Agent, server: dict[str, Any], why: str
) -> None:
    servers, unstarted = await ada.begins(mine={**server, "words": True})
    assert servers == {} and len(unstarted) == 1 and why in unstarted[0]


async def test_words_beside_what_can_have_none_says_so(ada: Agent) -> None:
    far = {"type": "http", "url": "https://example.com/mcp"}
    servers, unstarted = await ada.begins(far={**far, "words": True}, **{"two words": OFFERED}, near={"command": "x"})
    assert servers == {"far": far, "near": {"command": "x"}}
    assert "nothing beside a `url`" in unstarted[0] or "nothing beside a `url`" in unstarted[1]
    assert any("`two words`" in u and "1 to 32 letters" in u for u in unstarted)


async def test_what_another_agent_serves_has_a_word_for_who_asked_and_says_whose_it_is(ada: Agent) -> None:
    hub = ada.hub  # noqa: F811
    kit = await spawn(hub, name="kit")
    tomatoes = hub.store.place(21)
    assert tomatoes is not None
    circle = await hub.circle_of(21)
    await hub.serve_at(kit, "boards")
    await hub.offer(kit, tomatoes, "board", about="", folder=None, command=[])
    send = lambda: hub.hearth.ask(  # noqa: E731
        "POST", f"/circles/{circle}/offers/board/word", {"to": "ada", "text": "your move"}, by=account(hub, kit)
    )
    await ada.begins(board={"type": "offered"})
    with pytest.raises(Refused, match="hasn't asked for words"):
        await send()
    _, unstarted = await ada.begins(board=OFFERED)
    assert unstarted == []
    await send()
    await hub.catch_events()
    (word,) = items(hub, ada.id, "word")
    assert (word.from_name, word.text, word.wakes) == ("board", "your move", True)
    assert '<word from="board" by="kit"' in render([word], hub.store)
    assert items(hub, kit, "word") == []
    await ada.begins()  # leaving it out ends it
    with pytest.raises(Refused, match="hasn't asked for words"):
        await send()


async def test_a_word_says_nobody_else_is_behind_something_of_their_own(ada: Agent) -> None:
    await ada.hub.word_from(ada.id, "build", "done")
    await ada.hub.catch_events()
    (word,) = items(ada.hub, ada.id, "word")
    assert '<word from="build" at=' in render([word], ada.hub.store)


def test_the_guide_says_how_to_ask_for_words_and_that_servers_stop_otherwise() -> None:
    said = guide(warn_at=2, last_warning_at=1)
    assert "Your servers stop as you go idle" in said and '`"words": true`' in said and "HEARTH_WORD" in said
    assert (
        '`{"text": "your turn"}`' in said
        and f"{WORDS_AN_HOUR} words an hour" in said
        and f"together {WORDS_IN_ALL}" in said
    )


async def test_they_stop_one_at_once_and_it_stays_stopped_until_they_ask_for_it_again(ada: Agent) -> None:
    await offering.offer(ada.hub, "talker", "general", ada.command)
    call = {t.name: t.handler for t in tools.made_for(ada.hub, ada.runner)}
    await ada.begins(talker=OFFERED)
    ada.runner.in_turn = True  # in the middle of a turn, with something else running
    ada.runner.background.add("a build")
    for n in range(3):
        await ada.says(f"again {n}")
    await ada.hub.catch_events()
    said = (await call["stop_server"]({"name": "talker"}))["content"][0]["text"]
    assert not up(ada.pids[0]) and ada.runner.running == []
    assert "`talker` is stopped." in said and "3 of its messages you hadn't read won't come" in said
    assert ada.words() == []
    ada.runner.in_turn = False
    ada.runner.background.clear()
    ada.runner.client = None
    await ada.runner.keep_up()  # nor does it come back as wick starts, or their next session does
    _, unstarted = await ada.begins(talker=OFFERED)
    assert len(ada.pids) == 1 and "`talker` stays stopped, as you asked" in unstarted[0]
    await call["restart_servers"]({})
    assert (await ada.begins(talker=OFFERED))[1] == [] and up(ada.pids[1])
    refused = await call["stop_server"]({"name": "tolker"})
    assert refused["is_error"] and "yours are `talker`" in refused["content"][0]["text"]


async def test_what_they_mute_goes_on_running_and_has_no_word_for_them(ada: Agent) -> None:
    await offering.offer(ada.hub, "talker", "general", ada.command)
    call = {t.name: t.handler for t in tools.made_for(ada.hub, ada.runner)}
    await ada.begins(talker=OFFERED)
    await ada.says("one")
    await ada.hub.word_from(ada.id, "build", "done")
    await ada.hub.catch_events()
    said = (await call["mute"]({"names": ["talker"]}))["content"][0]["text"]
    assert "Muted: `talker`" in said and "1 you hadn't read won't come" in said
    assert "Error" in await ada.says("two")  # turned away, and it knows
    await ada.hub.catch_events()
    assert ada.words() == [("build", "done", True)] and up(ada.pids[0])  # and what isn't muted still has
    await call["mute"]({"names": []})
    await ada.says("three")
    await ada.hub.catch_events()
    assert ada.words()[-1] == ("talker", "three", True)


async def test_stopping_what_someone_else_serves_ends_its_words(ada: Agent) -> None:
    hub = ada.hub  # noqa: F811
    kit = await spawn(hub, name="kit")
    tomatoes = hub.store.place(21)
    assert tomatoes is not None
    await hub.serve_at(kit, "boards")
    await hub.offer(kit, tomatoes, "board", about="", folder=None, command=[])
    await ada.begins(board=OFFERED)
    assert len((await hub.heeding_of(ada.id))["words_from"]) == 1
    said = await ada.runner.stop_server("board")
    assert "`board` is out of your session" in said and not ada.runner.servers_changed()  # at once, mid-turn too
    assert "board" not in ada.runner.client._query.told[-1]
    assert (await hub.heeding_of(ada.id))["words_from"] == []
    _, unstarted = await ada.begins(board=OFFERED)
    assert "stays stopped" in unstarted[0] and (await hub.heeding_of(ada.id))["words_from"] == []
