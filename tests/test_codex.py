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
from test_hub import Woken, call, hub, posted, said, spawn, until, words_of  # noqa: F401 - `hub` is a fixture

from hearth import codex, room
from hearth.codex import CodexRunner
from hearth.config import Config, harness_of
from hearth.guide import guide, render
from hearth.hub import Hub
from hearth.store import Someone
from hearth.tools import Refused

ASTRA = "gpt-6.3-astra"


class MadeUpCodex:
    """Codex as these tests need it: `asked` holds what hearth asked, and `tell` says something happened."""

    def __init__(self) -> None:
        self.out: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def ask(self, method: str, **params: Any) -> Any:
        self.asked.append((method, params))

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
    monkeypatch.setattr("hearth.room.serving", lambda agent_id: False)
    monkeypatch.setattr("hearth.room.stop", lambda agent_id: None)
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


async def test_a_context_codex_would_compact_counts_as_full(ada: ScriptedCodex) -> None:
    await woken(ada, "go on")
    assert (await ada.on_hook({"hook_event_name": "PreCompact", "agent_id": "helper"}))["continue"] is False
    assert not ada.filled
    assert (await ada.on_hook({"hook_event_name": "PreCompact", "trigger": "auto"}))["continue"] is False
    ada.codex.end("interrupted")
    await until(lambda: (a := ada.store.agent(ada.id)) is not None and a.state == "ended")
    assert any("their context filled" in text for _, _, text in posted(ada.hub))


async def test_theyre_told_as_a_third_and_a_tenth_of_their_context_is_left(ada: ScriptedCodex) -> None:
    for used, notices in ((100_000, 0), (170_000, 1), (175_000, 1), (225_000, 2)):
        await woken(ada, "go on")
        ada.codex.tell(
            "thread/tokenUsage/updated",
            tokenUsage={"last": {"totalTokens": used}, "modelContextWindow": 258_400},
        )
        ada.codex.end()
        await until(lambda: not ada.busy)
        agent = ada.store.agent(ada.id)
        assert agent is not None and agent.warned == notices, used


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
    monkeypatch.setattr("hearth.hub.CodexRunner", WokenCodex)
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
    told = guide(host=None, warn_at=200_000, last_warning_at=50_000, codex=True)
    assert "about a third of it is left" in told and "200,000" not in told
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
    monkeypatch.setattr("hearth.room.codex_package", lambda: tmp_path / "package")
    lasting, fresh = token(9 * codex.A_DAY), token(10 * codex.A_DAY)
    (tmp_path / "fresh").write_text(fresh)

    def keep(access: str) -> None:
        tokens = {"access_token": access, "refresh_token": "renews-it", "account_id": "a", "id_token": "i"}
        (tmp_path / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": tokens}))

    keep(lasting)
    lent = await codex.access()
    assert lent == {"type": "chatgptAuthTokens", "accessToken": lasting, "chatgptAccountId": "a"}
    assert (await codex.access(spent=lent))["accessToken"] == fresh  # refused, though it says it lasts
    assert (await codex.access(spent=lent))["accessToken"] == fresh  # renewed already, for another room
    keep(token(3600))
    assert (await codex.access())["accessToken"] == fresh
    (tmp_path / "auth.json").unlink()
    with pytest.raises(RuntimeError, match="codex login"):
        await codex.access()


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
    monkeypatch.setattr("hearth.room.shutil.which", lambda name: str(npm / "bin" / "codex.js"))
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
    monkeypatch.setattr("hearth.hub.CodexRunner", WokenCodex)
    object.__setattr__(hub.config, "codex", True)
    ada = await spawn(hub, name="ada")
    await call(hub, ada, "spawn", place="21", model=ASTRA, name="kit")
    kit = hub.store.agent_named("kit")
    assert kit is not None
    await call(hub, kit.id, "send", place="21", text="hi")
    assert f'model="{ASTRA}"' in render([i for i in hub.store.unread(ada) if i.kind == "message"], hub.store)
