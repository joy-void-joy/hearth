"""Agents on Codex: what differs from Claude Code, with a made-up Codex. Nothing here reaches OpenAI."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import create_sdk_mcp_server
from test_hub import Woken, call, hub, posted, said, spawn, until, words_of  # noqa: F401 - `hub` is a fixture

from wick import codex, room
from wick.agent import how_full
from wick.codex import CodexRunner
from wick.config import Config, harness_of
from wick.guide import codex_base, codex_own, guide, render
from wick.hub import CODEX_OWN, Hub
from wick.store import Someone
from wick.tools import Refused

ASTRA = "gpt-6.3-astra"


class MadeUpCodex:
    """Codex as these tests need it: `asked` holds what wick asked, and `tell` says something happened."""

    def __init__(self) -> None:
        self.out: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def ask(self, method: str, **params: Any) -> Any:
        self.asked.append((method, params))

    async def request(self, method: str, params: dict[str, Any] | None) -> Any:
        self.asked.append((method, params or {}))

    def servers(self) -> list[dict[str, Any]]:
        """What Codex's own settings were told its servers are, each time."""
        return [p["edits"][0]["value"] for m, p in self.asked if m == "config/batchWrite"]

    def tell(self, method: str, thread: str = "t", **params: Any) -> None:
        self.out.put_nowait((method, {"threadId": thread, **params}))

    def message(self, text: str, phase: str | None = "final_answer", thread: str = "t") -> None:
        self.tell("item/completed", thread, item={"type": "agentMessage", "id": "m", "text": text, "phase": phase})

    def end(self, status: str = "completed", error: dict[str, Any] | None = None, thread: str = "t") -> None:
        self.tell("turn/completed", thread, turn={"id": "n", "status": status, "error": error})

    async def events(self) -> Any:
        while True:
            yield await self.out.get()

    async def disconnect(self) -> None: ...


class WokenCodex(Woken):
    """An agent on Codex, whose session never starts."""

    harness = "codex"


class ScriptedCodex(CodexRunner):
    """A real runner, whose Codex is made up."""

    def __init__(self, hub: Hub, agent_id: int) -> None:  # noqa: F811
        super().__init__(hub, agent_id)
        self.codex = MadeUpCodex()
        self.thread = "t"

    async def connect(self) -> Any:
        if self.client is None:
            self.client = self.codex
            self.reader = asyncio.create_task(self.read(self.client))  # type: ignore[arg-type]
        return self.client


@pytest.fixture
async def ada(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> ScriptedCodex:  # noqa: F811
    monkeypatch.setattr("wick.room.serving", lambda agent_id: False)
    monkeypatch.setattr("wick.room.stop", lambda agent_id: None)
    found = ScriptedCodex(hub, await spawn(hub, name="ada"))
    hub.runners[found.id] = found
    found.start()
    return found


async def woken(ada: ScriptedCodex, text: str) -> None:
    """Write to them, and wait until their Codex has been asked for a turn."""
    turns = len(ada.codex.asked)
    await ada.hub.heard(said(21, text))
    await until(lambda: len(ada.codex.asked) > turns)
    ada.codex.tell("turn/started", turn={"id": "n"})


def test_openais_models_run_on_codex_and_any_other_on_claude_code() -> None:
    assert [harness_of(m) for m in (ASTRA, "GPT-6-luna", "o3", "codex-mini")] == ["codex"] * 4
    assert [harness_of(m) for m in ("claude-opus-5-6", "opus", "fable", "m")] == ["claude"] * 4


async def test_only_the_last_words_of_their_own_turn_are_posted(ada: ScriptedCodex) -> None:
    await woken(ada, "how many bees?")
    ada.codex.message("I'll count them.", phase="commentary")
    ada.codex.message("a subagent's words", thread="another")
    ada.codex.end(thread="another")
    ada.codex.message("Twelve.")
    ada.codex.end()
    await until(lambda: not ada.busy)
    assert words_of(ada.hub, "ada") == ["Twelve."]
    assert "how many bees?" in ada.codex.asked[0][1]["input"][0]["text"]
    agent = ada.store.agent(ada.id)
    assert agent is not None and agent.session == "t" and agent.state == "idle"
    await woken(ada, "and now?")
    ada.codex.message("…")
    ada.codex.end()
    await until(lambda: not ada.busy)
    assert words_of(ada.hub, "ada") == ["Twelve."]


async def test_a_command_left_running_keeps_their_room_awake_and_wakes_them_as_it_finishes(ada: ScriptedCodex) -> None:
    await woken(ada, "render it")
    item = {"type": "commandExecution", "id": "c", "command": "render <bees>"}
    quick = {"type": "commandExecution", "id": "q", "command": "ls"}
    ada.codex.tell("item/started", item=quick)
    ada.codex.tell("item/completed", item={**quick, "exitCode": 0, "aggregatedOutput": "x"})
    ada.codex.tell("item/started", item=item)
    ada.codex.message("Rendering.")
    ada.codex.end()
    await until(lambda: not ada.busy)
    assert ada.background == {"c"}
    ada.codex.tell("item/completed", item={**item, "exitCode": 3, "aggregatedOutput": "y" * 5000 + "no bees"})
    await until(lambda: len(ada.codex.asked) == 2)
    told = ada.codex.asked[1][1]["input"][0]["text"]
    assert "exit code 3" in told and "`render &lt;bees>`" in told and "no bees" in told and len(told) < 3000
    assert "`ls`" not in told
    assert not ada.background


async def test_a_command_they_follow_themselves_isnt_told_of_again(ada: ScriptedCodex) -> None:
    await woken(ada, "render it")
    item = {"type": "commandExecution", "id": "c", "command": "render"}
    ada.codex.tell("item/started", item=item)
    ada.codex.end()
    await until(lambda: not ada.busy)
    await woken(ada, "is it done?")
    ada.codex.tell("item/commandExecution/terminalInteraction", itemId="c", processId="1", stdin="")
    ada.codex.tell("item/completed", item={**item, "exitCode": 0})
    ada.codex.message("Done.")
    ada.codex.end()
    await until(lambda: not ada.busy)
    assert ada.store.unread(ada.id) == []


async def test_what_reaches_them_mid_turn_comes_after_a_tool_and_never_to_a_subagent(ada: ScriptedCodex) -> None:
    await woken(ada, "count")
    await ada.hub.heard(said(21, "the brown ones too"))
    ran = {"hook_event_name": "PostToolUse", "tool_name": "Bash"}
    assert await ada.on_hook({**ran, "agent_id": "helper"}) == {}
    assert await ada.on_hook({**ran, "tool_name": "mcp__hearth__wait_inbox"}) == {}
    given = (await ada.on_hook(ran))["hookSpecificOutput"]
    assert given["hookEventName"] == "PostToolUse" and "the brown ones too" in given["additionalContext"]
    assert await ada.on_hook(ran) == {}


async def test_what_was_said_where_their_words_go_as_they_wrote_is_shown_before_theirs_is_posted(
    ada: ScriptedCodex,
) -> None:
    await woken(ada, "which seeds?")
    stop = {"hook_event_name": "Stop", "last_assistant_message": "The cherry ones."}
    assert await ada.on_hook(stop) == {}  # nothing came meanwhile
    ada.codex.message("The cherry ones.")
    await ada.hub.heard(said(21, "or the yellow ones?"))
    held = await ada.on_hook({**stop, "agent_id": "helper"})
    assert held == {}  # a subagent of theirs ends as it ends
    held = await ada.on_hook(stop)
    assert held["decision"] == "block" and "or the yellow ones?" in held["reason"]
    assert await ada.on_hook({**stop, "stop_hook_active": True}) == {}
    ada.codex.message("=")
    ada.codex.end()
    await until(lambda: words_of(ada.hub, "ada") == ["The cherry ones."])


async def test_a_session_on_codex_starts_from_hearths_instructions_in_place_of_codexs(ada: ScriptedCodex) -> None:
    agent = ada.store.agent(ada.id)
    assert agent is not None
    asked = ada.thread_asked(agent, "/home/agent")
    assert asked["baseInstructions"] == codex_base(agent.model)  # on resuming too, as `open` asks it each time
    assert asked["baseInstructions"].startswith(f"You're `{agent.model}`, a model made by OpenAI.")
    assert "nobody here is your user" in asked["baseInstructions"] and "`apply_patch`" in asked["baseInstructions"]
    assert "Codex's own" not in asked["developerInstructions"] and asked["developerInstructions"].startswith("# hearth")


async def test_those_on_codex_before_its_instructions_were_left_out_are_told_once(hub: Hub) -> None:  # noqa: F811
    on_codex, not_begun, on_claude = [await spawn(hub, name=name) for name in ("kit", "rue", "ada")]
    hub.store.update_agent(on_codex, model=ASTRA, session="t")
    hub.store.update_agent(not_begun, model=ASTRA, session=None)
    hub.store.update_agent(on_claude, session="s")
    hub.store.unset_marks(CODEX_OWN)
    await hub.settle_in()
    await hub.settle_in()

    def told(agent_id: int) -> list[str]:
        return [
            i.text
            for i in hub.store.unread(agent_id)
            if i.kind == "notice" and "hearth's own, in place of Codex's" in i.text
        ]

    assert told(on_codex) == [codex_own()] and told(not_begun) == told(on_claude) == []


async def test_a_context_codex_would_compact_counts_as_full(ada: ScriptedCodex) -> None:
    await woken(ada, "go on")
    assert (await ada.on_hook({"hook_event_name": "PreCompact", "agent_id": "helper"}))["continue"] is False
    assert not ada.filled
    assert (await ada.on_hook({"hook_event_name": "PreCompact", "trigger": "auto"}))["continue"] is False
    ada.codex.end("interrupted")
    await until(lambda: (a := ada.store.agent(ada.id)) is not None and a.state == "ended")
    assert any("their context filled" in text for _, _, text in posted(ada.hub))


async def test_theyre_told_how_full_their_context_is_mid_turn_as_each_step_leaves_it(ada: ScriptedCodex) -> None:
    await woken(ada, "go on")  # one long turn, as a proof is
    ran = {"hook_event_name": "PostToolUse", "tool_name": "Bash"}
    size = int(258_400 * 0.94)  # 242,896, told at 80,965 left and at 40,482
    for used, warned in ((100_000, 0), (170_000, 1), (175_000, 1), (210_000, 2)):
        ada.codex.tell(
            "thread/tokenUsage/updated",
            tokenUsage={"last": {"totalTokens": used}, "modelContextWindow": 258_400},
        )
        await until(lambda used=used: (a := ada.store.agent(ada.id)) is not None and a.context_used == used)
        agent = ada.store.agent(ada.id)
        assert agent is not None and agent.warned == warned and agent.context_size == size, used  # boards show it
        given = await ada.on_hook(ran)  # their next tool call, in the same turn
        if used in {170_000, 210_000}:
            assert "tokens of your context are left" in given["hookSpecificOutput"]["additionalContext"], used
        else:
            assert given == {}, used
    assert ada.busy and ada.ending is None
    ada.codex.tell(
        "thread/tokenUsage/updated", tokenUsage={"last": {"totalTokens": 236_000}, "modelContextWindow": 258_400}
    )
    await until(lambda: ada.ending is not None)
    told = (await ada.on_hook(ran))["hookSpecificOutput"]["additionalContext"]
    assert "Your context is full" in told and "`hand_off` before then still" in told
    ada.codex.end()
    await until(lambda: (a := ada.store.agent(ada.id)) is not None and a.state == "ended")


async def test_context_says_how_full_theirs_is_as_codex_said_it_last_in_the_turn(ada: ScriptedCodex) -> None:
    await woken(ada, "go on")
    assert how_full(*ada.context()).startswith("hearth doesn't know yet")
    ada.codex.tell(
        "thread/tokenUsage/updated", tokenUsage={"last": {"totalTokens": 121_448}, "modelContextWindow": 258_400}
    )
    await until(lambda: ada.usage)
    assert how_full(*ada.context()).startswith("About 121,448 of the 242,896 tokens your context holds are in it, 50%")
    ada.codex.end()


async def test_their_servers_change_in_codexs_own_settings_while_it_runs(ada: ScriptedCodex) -> None:
    await ada.connect()
    ada.hearth_servers = {"hearth": create_sdk_mcp_server("hearth", tools=[])}
    ada.given = {"hearth": await ada.reach("hearth", ada.hearth_servers["hearth"])}
    oracle = lambda: create_sdk_mcp_server("oracle", tools=[])  # noqa: E731 - served anew each time, as `again` does
    chess = {"command": "chess"}
    assert await ada.give_servers({"chess": chess, "oracle": oracle()}, kept=set(), again=False) == []
    (servers,) = ada.codex.servers()
    assert set(servers) == {"chess", "oracle", "hearth"} and servers["hearth"] == ada.given["hearth"]
    assert servers["chess"]["command"] == "chess" and servers["oracle"]["command"] == "socat"
    assert [m for m, _ in ada.codex.asked].count("config/mcpServer/reload") == 1  # taken in mid-turn, as it runs
    was = ada.socket_of["oracle"]
    await ada.give_servers({"chess": chess, "oracle": oracle()}, kept={"oracle"}, again=False)
    assert ada.codex.servers()[-1] == servers  # nothing for Codex to start again
    await ada.give_servers({"chess": chess, "oracle": oracle()}, kept=set(), again=True)
    out, back = ada.codex.servers()[-2:]
    assert "chess" not in out and back["chess"] == servers["chess"]  # out and back, so it starts again
    assert ada.socket_of["oracle"] != was and was not in ada.pipes.servers  # on a socket of its own, new
    now = ada.socket_of["oracle"]
    await ada.give_servers({}, kept=set(), again=False)
    assert set(ada.codex.servers()[-1]) == {"hearth"} and now not in ada.pipes.servers and "oracle" not in ada.socket_of
    assert ada.socket_of["hearth"] in ada.pipes.servers


async def test_a_turn_that_fails_says_so_where_they_speak(ada: ScriptedCodex) -> None:
    await woken(ada, "hi")
    ada.codex.end("failed", {"message": "usage limit reached", "codexErrorInfo": "usageLimitExceeded"})
    await until(lambda: not ada.busy)
    assert any("ended in an error" in text for who, _, text in posted(ada.hub) if who == "hearth")
    agent = ada.store.agent(ada.id)
    assert agent is not None and agent.state == "idle"


async def test_codex_is_whoever_runs_hearths_to_turn_on_and_forks_stay_with_what_can_read_them(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert isinstance(hub.new_runner(await spawn(hub)), Woken)
    monkeypatch.setattr("wick.hub.CodexRunner", WokenCodex)
    ada = await spawn(hub, name="ada")
    assert "hasn't turned on" in await call(hub, ada, "spawn", place="21", model=ASTRA)
    object.__setattr__(hub.config, "codex", True)
    assert "Not done: a fork" in await call(hub, ada, "spawn", place="21", model=ASTRA, fork=True)
    assert "Started kit" in await call(hub, ada, "spawn", place="21", model=ASTRA, name="kit", effort="persistent")
    kit = hub.store.agent_named("kit")
    assert kit is not None and kit.effort == "persistent" and isinstance(hub.runners[kit.id], WokenCodex)
    assert "effort is one of" in await call(hub, ada, "spawn", place="21", model="opus", effort="persistent")
    with pytest.raises(Refused, match="effort is one of"):
        by = Someone("person", 7, "Ben")
        await hub.spawn(by=by, place=21, topic=None, message=None, model="opus", effort="persistent")
    # Someone on Codex starting a Claude: an effort only Codex has doesn't come along.
    assert "Started lou" in await call(hub, kit.id, "spawn", place="21", model="opus", name="lou")
    lou = hub.store.agent_named("lou")
    assert lou is not None and lou.effort is None


def test_the_guide_tells_an_agent_on_codex_whats_so_for_them() -> None:
    told = guide(warn_at=200_000, last_warning_at=50_000, codex=True, size=242_896)
    assert "80,965 tokens are left, and once more at 40,482" in told and "in the middle of a turn too" in told
    assert "a command you left running" in told and "your Claude Code starts" not in told


def test_servers_of_their_own_are_said_as_codex_says_them() -> None:
    assert codex.own_server({"command": "uvx", "args": ["x"], "type": "stdio"}) == {"command": "uvx", "args": ["x"]}
    web = {"type": "http", "url": "https://x.example", "headers": {"A": "b"}}
    assert codex.own_server(web) == {"url": "https://x.example", "http_headers": {"A": "b"}}
    assert codex.own_server({"type": "sse", "url": "https://x.example"}) is None


async def test_hearths_tools_reach_a_room_over_a_socket(hub: Hub, tmp_path: Path) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    pipes = codex.Pipes(tmp_path / "p")
    reached = await pipes.tools("0", hub.tools_for(hub.runners[ada])["instance"])
    assert reached["command"] == "socat" and reached["args"][-1] == f"UNIX-CONNECT:{room.PIPES}/0.sock"
    reading, writing = await asyncio.open_unix_connection(str(tmp_path / "p" / "0.sock"), limit=codex.LONGEST)

    async def ask(number: int, method: str, **params: Any) -> dict[str, Any]:
        message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
        writing.write(json.dumps(message).encode() + b"\n")
        return json.loads(await asyncio.wait_for(reading.readline(), 5))["result"]

    who = {"name": "codex", "version": "0"}
    await ask(1, "initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo=who)
    writing.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    assert {"look", "send", "hand_off"} <= {t["name"] for t in (await ask(2, "tools/list"))["tools"]}
    looked = await ask(3, "tools/call", name="look", arguments={})
    assert "#garden › Tomatoes" in looked["content"][0]["text"]
    await pipes.close()
    assert await asyncio.wait_for(reading.read(), 5) == b""


# Its login.

RENEWS = """#!{python}
import json, os, sys
home = os.environ["CODEX_HOME"]
for line in sys.stdin:
    asked = json.loads(line)
    if asked["method"] == "account/read":
        assert asked["params"]["refreshToken"] is True
        with open(home + "/auth.json") as f:
            kept = json.load(f)
        with open(home + "/fresh") as f:
            kept["tokens"]["access_token"] = f.read()
        with open(home + "/auth.json", "w") as f:
            json.dump(kept, f)
    if "id" in asked:
        print(json.dumps({{"id": asked["id"], "result": {{}}}}), flush=True)
"""


def token(seconds: float) -> str:
    claims = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + seconds}).encode()).decode().rstrip("=")
    return f"head.{claims}.signature"


async def test_a_room_is_lent_an_access_token_renewed_on_the_machine_and_never_what_renews_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = tmp_path / "package" / "bin" / "codex"
    program.parent.mkdir(parents=True)
    program.write_text(RENEWS.format(python=sys.executable))
    program.chmod(0o755)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr("wick.room.codex_package", lambda config: tmp_path / "package")
    config = Config(data=tmp_path / "data")
    lasting, fresh = token(9 * codex.A_DAY), token(10 * codex.A_DAY)
    (tmp_path / "fresh").write_text(fresh)

    def keep(access: str) -> None:
        tokens = {"access_token": access, "refresh_token": "renews-it", "account_id": "a", "id_token": "i"}
        (tmp_path / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": tokens}))

    keep(lasting)
    lent = await codex.access(config)
    assert lent == {"type": "chatgptAuthTokens", "accessToken": lasting, "chatgptAccountId": "a"}
    assert (await codex.access(config, spent=lent))["accessToken"] == fresh  # refused, though it says it lasts
    assert (await codex.access(config, spent=lent))["accessToken"] == fresh  # renewed already, for another room
    keep(token(3600))
    assert (await codex.access(config))["accessToken"] == fresh
    (tmp_path / "auth.json").unlink()
    with pytest.raises(RuntimeError, match="codex login"):
        await codex.access(config)


async def test_a_codex_that_stops_says_why() -> None:
    stopped = codex.Codex([sys.executable, "-c", "import sys; sys.exit('no room for it')"])
    with pytest.raises(RuntimeError, match="no room for it"):
        await asyncio.wait_for(stopped.start(), 10)
    await stopped.disconnect()


def test_the_machines_codex_is_put_where_rooms_see_it_and_older_ones_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    npm = tmp_path / "lib" / "@openai" / "codex"
    package = npm / "node_modules" / "@openai" / "codex-linux-x64" / "vendor" / "x86_64"
    (package / "bin").mkdir(parents=True)
    (npm / "bin").mkdir()
    (npm / "bin" / "codex.js").write_text("")
    (package / "bin" / "codex").write_text("one")
    monkeypatch.setattr("wick.room.shutil.which", lambda name: str(npm / "bin" / "codex.js"))
    config = Config(data=tmp_path / "data")
    for version in ("1.0", "2.0", "2.0"):
        (package / "codex-package.json").unlink(missing_ok=True)
        (package / "codex-package.json").write_text(json.dumps({"version": version}))
        room.ensure_codex(config)
    assert {f.name for f in config.codex_files.iterdir()} == {"2.0", "current"}
    assert (config.codex_files / "current" / "bin" / "codex").read_text() == "one"


async def test_messages_from_agents_on_codex_say_which_model_wrote_them(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("wick.hub.CodexRunner", WokenCodex)
    object.__setattr__(hub.config, "codex", True)
    ada = await spawn(hub, name="ada")
    await call(hub, ada, "spawn", place="21", model=ASTRA, name="kit")
    kit = hub.store.agent_named("kit")
    assert kit is not None
    await call(hub, kit.id, "send", place="21", text="hi")
    assert f'model="{ASTRA}"' in render([i for i in hub.store.unread(ada) if i.kind == "message"], hub.store)
