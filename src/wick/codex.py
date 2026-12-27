"""An agent on one of OpenAI's models: one Codex conversation in their room, for as long as they're here.

What an agent is, what reaches them and where their words go are the same as
for one on Claude Code (`wick.agent`). This holds what differs:

- Codex runs in their room as its app server, which wick talks with over its
  stdin and stdout, a line of JSON a message (`Codex`).
- hearth's tools, and those of servers offered to them, don't come over that
  pipe: Codex would fix them for good as a session starts. They're MCP servers
  on sockets only that room sees (`Pipes`), which `socat` carries in the room.
- What reaches them during a turn comes with their next tool call, as for
  Claude Code, through Codex's own hook after each, which asks wick over a
  socket too. Codex runs no hook it hasn't recorded as trusted, so wick
  records its own as each session starts.
- Codex compacts a context at about nine tenths, whatever its settings say. Its
  hook before that refuses, which stops the turn, and that context counts as
  full. (Measured on Codex 0.179: at any effort, `persistent` included.)
- Codex starts no turn as a command left running finishes, so wick tells them.
- Its login is an access token of whoever runs hearth's own Codex login, lent as
  the session starts and kept only in Codex's memory. What renews it never
  reaches a room: their own Codex renews it, on the machine (`access`).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import time
import tomllib
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, cast

import anyio
from mcp import types as mcp_types
from mcp.shared.message import SessionMessage

from wick import room
from wick.agent import FILLED, Runner
from wick.config import Config
from wick.guide import guide, written

log = logging.getLogger("wick.codex")

LONGEST = 256 * 1024 * 1024
"""The longest line taken from a room, in bytes: a picture a tool gives is in one."""
A_DAY = 86400
COMPACTS_AT = 0.94
"""How much of the context Codex names is used as it would compact: nine tenths of the model's, of which it names 95%."""
OUTPUT_SHOWN = 2_000
"""How much of the end of a finished command's output an agent is shown, in characters."""


class Refusal(Exception):
    """What Codex answered instead of doing what was asked."""


class Codex:
    """Codex's app server: what wick asks of it, and what it says."""

    def __init__(self, command: Sequence[str], *, renew: Callable[[], Awaitable[dict[str, Any]]] | None = None) -> None:
        self.command = list(command)
        self.renew = renew
        """What gives it a fresh access token, once the one it was lent has run out."""
        self.process: asyncio.subprocess.Process | None = None
        self.count = 0
        self.asked: dict[int, asyncio.Future[Any]] = {}
        self.said: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        self.tasks: set[asyncio.Task[None]] = set()
        self.last_words: list[str] = []
        """The last it wrote to stderr, to say why it stopped."""

    async def start(self) -> None:
        pipe = asyncio.subprocess.PIPE
        self.process = await asyncio.create_subprocess_exec(
            *self.command, stdin=pipe, stdout=pipe, stderr=pipe, limit=LONGEST
        )
        self.keep(self.listen())
        self.keep(self.overhear())
        await self.ask(
            "initialize",
            clientInfo={"name": "hearth", "title": "hearth", "version": "0.1.0"},
            capabilities={"experimentalApi": True},
        )
        self.send({"method": "initialized"})

    def keep(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def send(self, message: dict[str, Any]) -> None:
        assert self.process is not None and self.process.stdin is not None
        self.process.stdin.write(json.dumps(message).encode() + b"\n")

    async def ask(self, method: str, **params: Any) -> Any:
        """Ask it to do something, and return its answer. `Refusal` says what it answered instead."""
        if self.process is None or self.process.returncode is not None:
            raise RuntimeError(self.why_stopped())
        self.count += 1
        number, answer = self.count, asyncio.get_running_loop().create_future()
        self.asked[number] = answer
        self.send({"id": number, "method": method, "params": params})
        try:
            return await answer
        finally:
            self.asked.pop(number, None)

    async def listen(self) -> None:
        """Take in what it says: answers to what was asked, what it asks, and what happens."""
        assert self.process is not None and self.process.stdout is not None
        try:
            while line := await self.process.stdout.readline():
                message = json.loads(line)
                if "method" not in message:
                    answer = self.asked.get(message["id"])
                    if answer is None or answer.done():
                        continue
                    if error := message.get("error"):
                        answer.set_exception(Refusal(str(error.get("message") or error)))
                    else:
                        answer.set_result(message.get("result"))
                elif "id" in message:
                    self.keep(self.answer(message["id"], message["method"]))
                else:
                    self.said.put_nowait((message["method"], message.get("params") or {}))
        finally:
            await asyncio.sleep(0)  # its last words to stderr, if they came with its end
            for answer in list(self.asked.values()):
                if not answer.done():
                    answer.set_exception(RuntimeError(self.why_stopped()))
                    answer.exception()  # taken note of, whether or not anyone still waits for it
            self.said.put_nowait(None)

    async def overhear(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        while line := await self.process.stderr.readline():
            self.last_words = [*self.last_words[-4:], line.decode(errors="replace").strip()]
            log.debug("codex: %s", self.last_words[-1])

    async def answer(self, number: Any, method: str) -> None:
        """Answer what it asks: a fresh access token. Nothing else needs asking, in a room."""
        if method == "account/chatgptAuthTokens/refresh" and self.renew is not None:
            try:
                fresh = await self.renew()
                self.send({"id": number, "result": {k: v for k, v in fresh.items() if k != "type"}})
                return
            except Exception:
                log.warning("couldn't renew Codex's login", exc_info=True)
        self.send({"id": number, "error": {"code": -32601, "message": "hearth doesn't answer this"}})

    def why_stopped(self) -> str:
        return f"Codex stopped by itself: {' '.join(self.last_words) or 'it said nothing'}"

    async def events(self) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """What happens, as it happens, until it stops."""
        while (event := await self.said.get()) is not None:
            yield event

    async def disconnect(self) -> None:
        process = self.process
        if process is not None and process.returncode is None:
            if process.stdin is not None:
                process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                process.kill()
                await process.wait()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


# Its login, on the machine.


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def kept_login() -> dict[str, Any]:
    """The Codex login of whoever runs hearth, as `account/login/start` takes it, without what renews it."""
    path = codex_home() / "auth.json"
    try:
        kept = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        msg = f"no Codex login in {path} (`codex login` makes one, if Codex keeps logins in files): {error}"
        raise RuntimeError(msg) from None
    tokens = kept.get("tokens") or {}
    if tokens.get("access_token") and tokens.get("account_id"):
        return {
            "type": "chatgptAuthTokens",
            "accessToken": tokens["access_token"],
            "chatgptAccountId": tokens["account_id"],
        }
    if key := kept.get("OPENAI_API_KEY"):
        return {"type": "apiKey", "apiKey": key}
    msg = f"{path} holds no login hearth can use: `codex login` makes one"
    raise RuntimeError(msg)


def lasts(login: dict[str, Any]) -> float:
    """How long a login lasts from now, in seconds, as its token says."""
    if login["type"] == "apiKey":
        return float("inf")
    try:
        claims = login["accessToken"].split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["exp"]) - time.time()
    except LookupError, ValueError, TypeError:
        return float("inf")  # it doesn't say: Codex asks for another once it's refused


renewing = asyncio.Lock()


async def access(*, spent: dict[str, Any] | None = None) -> dict[str, Any]:
    """The login a room is lent. Renewed first if it's `spent`, or runs out within a day: by the machine's own Codex,
    where the login is, since renewing it from two places at once would undo it."""
    async with renewing:
        login = kept_login()
        if login != spent and lasts(login) > A_DAY:
            return login
        log.info("having Codex renew its login")
        codex = Codex([str(room.codex_package() / "bin" / "codex"), "app-server"])
        try:
            async with asyncio.timeout(30):
                await codex.start()
                await codex.ask("account/read", refreshToken=True)
        finally:
            await codex.disconnect()
        return kept_login()


def their_effort() -> str | None:
    """How hard models think in the Codex settings of whoever runs hearth, if they say."""
    try:
        said = tomllib.loads((codex_home() / "config.toml").read_text()).get("model_reasoning_effort")
    except OSError, tomllib.TOMLDecodeError:
        return None
    return str(said) if said else None


# What reaches a room over sockets.


class Pipes:
    """The sockets wick listens on for one room, in a folder only that room sees."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.servers: list[asyncio.Server] = []

    async def listen(self, name: str, talk: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Any]) -> list[str]:
        """Listen on a socket, and return the command that reaches it from the room."""
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{name}.sock"
        path.unlink(missing_ok=True)

        async def met(reading: asyncio.StreamReader, writing: asyncio.StreamWriter) -> None:
            try:
                await talk(reading, writing)
            except ConnectionError:
                pass
            except Exception:
                log.warning("a socket of wick's failed", exc_info=True)
            finally:
                writing.close()

        self.servers.append(await asyncio.start_unix_server(met, path=str(path), limit=LONGEST))
        return ["socat", "-t", str(A_DAY), "-", f"UNIX-CONNECT:{room.PIPES}/{path.name}"]

    async def tools(self, name: str, server: Any) -> dict[str, Any]:
        """Serve an MCP server of hearth's, and return how Codex reaches it."""

        async def talk(reading: asyncio.StreamReader, writing: asyncio.StreamWriter) -> None:
            into, heard = anyio.create_memory_object_stream[SessionMessage | Exception](100)
            says, out = anyio.create_memory_object_stream[SessionMessage](100)

            async def take_in() -> None:
                async with into:
                    while line := await reading.readline():
                        await into.send(SessionMessage(mcp_types.jsonrpc_message_adapter.validate_json(line)))

            async def give_out() -> None:
                async for message in out:
                    writing.write(message.message.model_dump_json(by_alias=True, exclude_unset=True).encode() + b"\n")
                    await writing.drain()

            async with anyio.create_task_group() as both:
                both.start_soon(take_in)
                both.start_soon(give_out)
                await server.run(heard, says, server.create_initialization_options())
                both.cancel_scope.cancel()

        command, *args = await self.listen(name, talk)
        return {"command": command, "args": args}

    async def hook(self, answer: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]) -> list[str]:
        """Answer Codex's hooks, and return the command that asks."""

        async def talk(reading: asyncio.StreamReader, writing: asyncio.StreamWriter) -> None:
            writing.write(json.dumps(await answer(json.loads(await reading.read()))).encode())
            await writing.drain()

        return await self.listen("hook", talk)

    async def close(self) -> None:
        for server in self.servers:
            server.close()
            server.close_clients()
        self.servers = []


def own_server(server: dict[str, Any]) -> dict[str, Any] | None:
    """An MCP server from `~/mcp.json`, as Codex's settings say it, or none if it's of a kind Codex has no word for."""
    if server.get("command"):
        return {k: server[k] for k in ("command", "args", "env") if k in server}
    if server.get("url") and server.get("type") != "sse":
        return {"url": server["url"], **({"http_headers": server["headers"]} if server.get("headers") else {})}
    return None


def hooked(event: str, command: Sequence[str], **more: Any) -> list[str]:
    """What tells Codex, as it starts, to run a command on one of its events."""
    settings = "".join(f", {k} = {json.dumps(v)}" for k, v in more.items())
    line = json.dumps(" ".join(command))  # nothing in it needs quoting; TOML takes JSON's strings
    return ["-c", f'hooks.{event} = [{{ hooks = [{{ type = "command", command = {line}{settings} }}] }}]']


async def trust_hooks(codex: Codex, folder: str) -> None:
    """Have Codex record the hooks wick gave it as trusted: it lists others, and runs none, until someone does."""
    listed = await codex.ask("hooks/list", cwds=[folder])
    given = [h for each in listed["data"] for h in each["hooks"] if h.get("source") == "sessionFlags"]
    states = {h["key"]: {"trusted_hash": h["currentHash"]} for h in given if h.get("trustStatus") != "trusted"}
    if states:
        edit = {"keyPath": "hooks.state", "value": states, "mergeStrategy": "upsert"}
        await codex.ask("config/batchWrite", edits=[edit], reloadUserConfig=True)


SETTINGS = {
    "web_search": "live",
    # An agent's Codex takes instructions from wick's guide, not from files in their view of hearth, which others write too.
    "project_doc_max_bytes": 0,
    "skills": {"include_instructions": False},
    # None of the login's ChatGPT connectors, as none of Claude Code's; `notes/` rather than Codex's own memory; and
    # no goals, with which Codex starts turns by itself.
    "features": {"apps": False, "plugins": False, "memories": False, "goals": False},
}
"""What wick needs of Codex, whatever an agent's own settings in their room say."""


def text_of(words: str) -> list[dict[str, Any]]:
    return [{"type": "text", "text": words, "text_elements": []}]


class CodexRunner(Runner):
    """What `Runner` is to an agent on Claude Code, to one on Codex."""

    harness = "codex"

    def __init__(self, hub: Any, agent_id: int) -> None:
        super().__init__(hub, agent_id)
        self.pipes = Pipes(room.pipes(hub.config, agent_id))
        self.thread = ""
        """Codex's name for their conversation."""
        self.effort: str | None = None
        self.said = ""
        """The last words of the turn they're in, so far."""
        self.usage: dict[str, Any] = {}
        self.filled = False
        """Whether Codex would have compacted their context: it's full."""
        self.commands: dict[str, str] = {}
        """The commands of theirs that are running, by Codex's name for each."""
        self.left_running: set[str] = set()
        """Those of them still running as a turn ended, so hearth tells them once they finish."""

    async def start_offered(self, own: dict[str, Any], *, idle: bool = False) -> tuple[dict[str, Any], list[str]]:
        servers, unstarted = await super().start_offered(own, idle=idle)
        kept: dict[str, Any] = {}
        for name, server in servers.items():
            found = server if server.get("type") == "sdk" else own_server(server)
            if found is None:
                unstarted.append(
                    f"`{name}` in `~/mcp.json` didn't start: Codex, which runs you, takes servers with a `command`, or a `url` over HTTP."
                )
            else:
                kept[name] = found
        return kept, unstarted

    async def open(self, servers: dict[str, Any]) -> Codex:
        config: Config = self.hub.config
        agent = self.store.agent(self.id)
        assert agent is not None
        if not config.codex:
            msg = "`codex` is off in config.toml, and this agent's model runs on it"
            raise RuntimeError(msg)
        login = await access()

        async def renew() -> dict[str, Any]:
            nonlocal login
            login = await access(spent=login)
            return login

        hook = await self.pipes.hook(self.on_hook)
        reached: dict[str, Any] = {}
        for n, (name, server) in enumerate({**servers, "hearth": self.hub.tools_for(self)}.items()):
            found = await self.pipes.tools(str(n), server["instance"]) if server.get("type") == "sdk" else server
            reached[name] = {**found, "tool_timeout_sec": A_DAY, "default_tools_approval_mode": "approve"}
        hooks = [*hooked("PostToolUse", hook, additionalContextLimit=0), *hooked("PreCompact", hook)]
        script = str(room.script_of(config, self.id, self.harness))
        codex = Codex([script, *hooks, "app-server"], renew=renew)
        try:
            await codex.start()
            await codex.ask("account/login/start", **login)
            folder = f"{room.HOME}/{agent.starts_in}"
            await trust_hooks(codex, folder)
            self.effort = await self.effort_for(codex, agent.model, agent.effort or their_effort())
            asked = {
                "model": agent.model,
                "cwd": folder,
                # Their room is the sandbox, so Codex needs none of its own, and asks nobody.
                "approvalPolicy": "never",
                "sandbox": "danger-full-access",
                "config": {**SETTINGS, "mcp_servers": reached},
                "developerInstructions": guide(
                    host=self.hub.host(),
                    everyone=self.hub.everyones(),
                    commons=agent.starts_in == "commons",
                    warn_at=config.warn_at,
                    last_warning_at=config.last_warning_at,
                    web=self.hub.web_url("<your name>"),
                    gpu=config.gpu,
                    app=self.hub.app,
                    pages=bool(config.pages_url),
                    codex=True,
                ),
            }
            if agent.session is not None:
                begun = await codex.ask("thread/resume", threadId=agent.session, excludeTurns=True, **asked)
            elif self.forking_from is not None:
                begun = await codex.ask("thread/fork", threadId=self.forking_from, excludeTurns=True, **asked)
            else:
                begun = await codex.ask("thread/start", **asked)
        except BaseException:
            await codex.disconnect()
            raise
        self.thread = begun["thread"]["id"]
        self.said, self.filled = "", False
        return codex

    async def effort_for(self, codex: Codex, model: str, wanted: str | None) -> str | None:
        """How hard their model thinks: as wanted, if it can, or as it does by itself."""
        listed = (await codex.ask("model/list", includeHidden=True))["data"]
        found = next((m for m in listed if m["model"] == model), None)
        can = {e["reasoningEffort"] for e in found["supportedReasoningEfforts"]} if found else {wanted}
        return wanted if wanted in can else None

    async def ask(self, client: Codex, text: str, asked: str) -> None:
        effort = {"effort": self.effort} if self.effort else {}
        await client.ask("turn/start", threadId=self.thread, clientUserMessageId=asked, input=text_of(text), **effort)

    async def on_hook(self, given: dict[str, Any]) -> dict[str, Any]:
        """Answer a hook of Codex's: what reached them since, after a tool call of theirs, and never a compaction."""
        if given.get("hook_event_name") == "PreCompact":
            self.filled = self.filled or not given.get("agent_id")
            return {"continue": False, "stopReason": "hearth compacts no context"}
        if given.get("agent_id"):
            return {}  # a subagent of theirs: what reaches them is theirs to read
        return cast("dict[str, Any]", await self.after_tool(given, None, None))

    async def read(self, client: Codex) -> None:
        """Take in everything Codex says while it runs: each turn, and the commands they leave running."""
        try:
            async for method, given in client.events():
                if given.get("threadId") not in {None, self.thread}:
                    continue  # a subagent of theirs
                await self.happened(method, given)
        finally:
            self.woken.set()

    async def happened(self, method: str, given: dict[str, Any]) -> None:
        item = given.get("item") or {}
        match method, item.get("type"):
            case "turn/started", _:
                self.in_turn, self.said = True, ""
                self.store.update_agent(self.id, state="running")
            case "item/started", "commandExecution":
                self.commands[item["id"]] = item.get("command") or "a command"
                self.background.add(item["id"])
            case "item/commandExecution/terminalInteraction", _:
                self.left_running.discard(given.get("itemId", ""))  # they're following it themselves
            case "item/completed", "commandExecution":
                self.command_finished(item)
            case "item/completed", "agentMessage":
                if item.get("phase") != "commentary":
                    self.said = item.get("text") or ""
            case "thread/tokenUsage/updated", _:
                self.usage = given["tokenUsage"]
            case "turn/completed", _:
                self.left_running |= self.background
                await self.turn_over(self.after(given["turn"]), session=self.thread, answered=self.asked is not None)
            case _:
                pass

    def command_finished(self, item: dict[str, Any]) -> None:
        self.background.discard(item["id"])
        command = self.commands.pop(item["id"], None) or item.get("command") or "a command"
        if item["id"] in self.left_running:
            self.left_running.discard(item["id"])
            output = (item.get("aggregatedOutput") or "").strip()
            shown = f"…{output[-OUTPUT_SHOWN:]}" if len(output) > OUTPUT_SHOWN else output
            wrote = f" The end of what it wrote:\n\n{written(shown)}" if shown else " It wrote nothing."
            self.store.reach(
                self.id,
                kind="notice",
                from_name="hearth",
                from_kind="hearth",
                text=f"What you left running finished, with exit code {item.get('exitCode')}: `{written(command)}`.{wrote}",
            )
            self.wake()
        self.woken.set()

    async def after(self, turn: dict[str, Any]) -> None:
        """What comes after a turn: its last words posted, or what went wrong said, and how full their context is minded."""
        error = turn.get("error") or {}
        if self.filled or error.get("codexErrorInfo") == "contextWindowExceeded":
            self.ending = self.ending or FILLED
            return
        if turn.get("status") != "completed":
            await self.went_wrong(str(error.get("message") or f"the turn was {turn.get('status')}"))
            return
        await self.say_last(self.said.strip())
        window = self.usage.get("modelContextWindow")
        if window:
            left = int(window * COMPACTS_AT) - int(self.usage["last"]["totalTokens"])
            await self.mind_the_context(left, (window // 3, window // 10))

    async def disconnect(self, *, keep_serving: bool = False) -> None:
        await super().disconnect(keep_serving=keep_serving)
        await self.pipes.close()
        self.commands.clear()
        self.left_running.clear()


async def hello(config: Config, model: str) -> str:
    """Have Codex in a room of its own say hello, to see that its login and the room work, without Discord."""
    script = room.prepare(config, 0, "check", harness="codex")
    codex = Codex([str(script), "app-server"])
    said = ""
    try:
        async with asyncio.timeout(120):
            await codex.start()
            await codex.ask("account/login/start", **await access())
            asked = {"approvalPolicy": "never", "sandbox": "danger-full-access", "config": SETTINGS}
            thread = (await codex.ask("thread/start", model=model, cwd=room.VIEW, ephemeral=True, **asked))["thread"]
            words = "Say hello in one short sentence, and say which model you are."
            await codex.ask("turn/start", threadId=thread["id"], input=text_of(words), effort="low")
            async for method, given in codex.events():
                if method == "item/completed" and given["item"]["type"] == "agentMessage":
                    said = given["item"]["text"]
                if method == "turn/completed":
                    error = given["turn"].get("error")
                    return f"error: {error.get('message')}" if error else said
        return f"error: {codex.why_stopped()}"
    finally:
        with contextlib.suppress(Exception):
            await codex.disconnect()
