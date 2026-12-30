"""An agent's session: one Claude Code conversation in their room, for as long as they're here.

An agent on one of OpenAI's models has a Codex conversation instead: `wick.codex` holds what differs.

Each agent has one task (`Runner.run`) that owns their session:

- Something waking them while they're idle starts a turn with it. Their room
  starts first if it was stopped, resuming the same conversation.
- What woke them moves where their last words go (`here`) to where it was
  said, and what reaches them ends by saying where that is.
- Whatever reaches them during a turn comes with their next tool call
  (`after_tool`), and whatever comes after their last one starts another turn.
- However much has waited, only so much of it comes whole at once: what they
  take whole (`whole_up_to`, kept on hearth), and never more than half of what
  their context has left before it's full. What's to them comes first, then
  the newest, and the rest of each place as a glance (`folded`), so a long
  sleep can't fill their context before they've chosen what to read.
- A turn's last words are posted where they go, but `…` alone, or nothing.
  If something was said there while they wrote them, they're shown it first,
  as their turn would end (`before_stop`), and choose: post them as they were
  (`=`), other words, or nothing.
- A turn woken by something said has them writing there, on hearth, which
  whoever reads there sees, and they're shown who else is (`<writing>`).
- While a turn runs that something said woke, Discord shows typing where its
  last words will go (`show_typing`), for `TYPING_FOR` at most.
- As each step of their model's is done, mid-turn, wick looks at how full
  their context is, keeps it for boards to show, and tells them once at each
  of the two marks, with their next tool call: a turn that fills it can be
  long. A context that's full ends them as that turn ends, and they're told,
  since `hand_off` still has room then. `context` says the same whenever they
  ask.
- A room idle for a while is stopped. Nothing is lost: the conversation is
  kept, the room keeps what they put in it, and the next thing that wakes them
  resumes it. A room serving on port 8000 stays awake, their Claude Code
  stopped, until nothing serves there any more.
- A server they ask for words from (`"words": true` beside it in
  `~/mcp.json`) stays up while they're idle, so it can bring them back: wick runs
  it rather than their Claude Code, and the next session takes up the one that's
  running. It starts with wick too, before anything wakes them.
- Their Claude Code starts with hearth's tools and the MCP servers they gave
  themselves in `~/mcp.json`, what's offered on hearth that they take among
  them (`wick.offering`): what whoever runs hearth serves runs on the machine,
  what another agent serves is reached through their door, and the rest runs in
  their room. Once that changes, what they took is offered anew, or they ask,
  their session is given them anew while it runs, mid-turn too, with their
  next tool call (`renew_servers`): what's new starts, what's left out stops,
  and nothing else of the session starts again. Of hearth's tools, one that
  has changed since their session loaded it comes under a new name
  (`wick.tools`), which takes a session of its own.
- A session that fails is tried again on the next thing that reaches them, or
  a while later for a reminder, and its places are told once, not each time.

Claude Code also runs turns of its own: when something they started in the
background finishes (a command, a subagent, a monitor), it starts a turn to
take it in, between the turns wick starts. So one reader (`read`) takes in
everything their Claude Code says, for as long as it runs, and each turn's last
words, whoever started it, are posted as any turn's are. A turn wick starts
is known by the id its prompt carries. While something runs in the background,
their room stays awake, since sleeping would stop it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from pathlib import Path
from collections.abc import AsyncIterator, Awaitable, Mapping
from typing import TYPE_CHECKING, Any, cast

from claude_agent_sdk import (
    TERMINAL_TASK_STATUSES,
    AssistantMessage,
    ClaudeAgentOptions,
    CLIJSONDecodeError,
    ClaudeSDKClient,
    HookJSONOutput,
    HookMatcher,
    ResultMessage,
    SystemMessage,
    TaskNotificationMessage,
    TaskStartedMessage,
    TaskUpdatedMessage,
)

from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

from wick import models, offering, room
from wick.door import Door, WordDoor
from wick.guide import (
    MEANWHILE,
    WHOLE_UP_TO,
    Fold,
    base,
    fold,
    guide,
    marks_for,
    render,
    replies_to,
    tokens_in,
    writing_now,
)
from wick.hearth import Refused
from wick.offering import Running
from wick.spotify import Connected, offered_as
from wick.store import Item, Someone

if TYPE_CHECKING:
    from claude_agent_sdk.types import EffortLevel

    from wick.config import Config
    from wick.hub import Hub

log = logging.getLogger("wick.agent")

SILENT = {"", "…", "..."}
"""Last words that post nothing."""
AS_WRITTEN = "="
"""Last words that post what they'd written before they were shown what came meanwhile, as they wrote it."""

LONGEST = 256 * 1024 * 1024
"""The longest line wick reads from what runs an agent, Claude Code or Codex: one message, as each writes them. A
picture an agent looks at comes in one, as base64, and the Agent SDK's own limit, a megabyte, ended sessions on it."""

LAST_WORDS = 10
"""How many lines their Claude Code last wrote to stderr are kept, for the log to say as its session fails."""

FULL = 10_000
"""Tokens left at which a context counts as full: the next turn would most likely not fit."""

WHOLE_AT_LEAST = 1_000
"""About how many tokens of what has waited comes whole however little room is left: the least hearth takes for
`whole_up_to`, and too little to fill a context that isn't full already."""

TYPING_AGAIN = 8.0
"""How often typing is shown again, in seconds: Discord shows it for about ten."""

TYPING_FOR = 120.0
"""How long a turn shows typing at most, in seconds, so long work isn't taken for a reply being written."""

FILLED = "their context filled before they handed off"
"""Why an agent ends whose context filled."""

RENEWS_WITHIN = 60.0
"""How long what comes after a tool call waits for their servers to be as they now have them, in seconds: past that,
it comes without the word on it, which follows once they are."""


def as_told(server: Mapping[str, Any]) -> dict[str, Any]:
    """A server as Claude Code is told of it: for one served from wick's own process, all but that, as the SDK does."""
    return {k: v for k, v in server.items() if k != "instance"}


async def set_servers(query: Any, servers: dict[str, Any]) -> list[str]:
    """Tell Claude Code every MCP server its session has now, which it takes in at once, mid-turn too: what it isn't
    told of stops, what's new or told of otherwise starts, and the rest stay as they are. Return what went wrong.
    (Measured on Claude Code 2.1.358, in a room: a server given this way mid-turn was found by searching, and called,
    in that turn; one left out stopped, cutting off a call to it.)"""
    said = await query._send_control_request({"subtype": "mcp_set_servers", "servers": servers})
    errors = (said or {}).get("errors") or {}
    return [f"`{name}` didn't start: {why}." for name, why in errors.items()]


async def serve_in(query: Any, name: str, instance: Any | None) -> None:
    """Have the SDK serve `instance` to Claude Code as `name`, or nothing, closing what it served as that before. The
    SDK takes them only as a session begins, so this is done as it does it."""
    was = query._sdk_mcp_bridges.pop(name, None)
    query.sdk_mcp_servers.pop(name, None)
    if instance is not None:
        query.sdk_mcp_servers[name] = instance
        query._sdk_mcp_bridges[name] = SdkMcpBridge(name, instance)
    if was is not None:
        await was.aclose()


def in_context(usage: Mapping[str, Any]) -> int:
    """How many tokens are in a context once a step of the model's is done, as that step's usage says: what it read,
    cached or not, and what it wrote."""
    read = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    return sum(int(usage.get(each) or 0) for each in read)


def how_full(used: int | None, size: int | None) -> str:
    """What `context` says of a context, as far as wick knows it."""
    if used is None:
        return "hearth doesn't know yet how full your context is: it learns as your model takes its next step."
    if not size:
        return f"About {used:,} tokens are in your context. How many it holds, hearth learns as this turn ends."
    left = size - used
    return (
        f"About {used:,} of the {size:,} tokens your context holds are in it, {round(100 * used / size)}%, "
        f"so about {left:,} are left. It counts as full with {FULL:,} left, since a turn most likely wouldn't fit then."
    )


def answers(result: ResultMessage, asked: str) -> bool:
    """Whether a turn's result answers the prompt wick sent with the id `asked`.

    A turn takes in every prompt sent while it runs, so a turn of their Claude
    Code's own can answer one. Where the CLI names no prompt at all, a turn
    started by a person's words is taken for wick's, and one of its own isn't.
    """
    taken = list(result.user_message_uuids or ([result.user_message_uuid] if result.user_message_uuid else []))
    if taken:
        return asked in taken
    origin = result.origin or {}
    return origin.get("kind") in {None, "human"}


async def prompt(text: str, asked: str) -> AsyncIterator[dict[str, Any]]:
    """What wick sends to start a turn: their words, with an id the turn's result names as it answers them."""
    yield {"type": "user", "message": {"role": "user", "content": text}, "parent_tool_use_id": None, "uuid": asked}


def why_failed(error: BaseException, not_awake: str | None) -> str | None:
    """What a session's failing is put down to, for whoever's where its agent speaks: why their room stayed asleep, as
    the script that wakes it said, outside the room, or a message from their Claude Code too long to read. Nothing,
    where wick can't tell: what their Claude Code wrote to stderr goes to the log alone, being anything at all."""
    if not_awake:
        return not_awake
    if isinstance(error, CLIJSONDecodeError):
        return f"their Claude Code sent a message longer than wick reads, {LONGEST // 2**20} MiB"
    return None


class Runner:
    harness = "claude"
    """What runs their model in their room: Claude Code, or Codex (`wick.codex`)."""

    def __init__(self, hub: Hub, agent_id: int) -> None:
        self.hub = hub
        self.id = agent_id
        self.client: Any = None
        """What hearth talks with their Claude Code through, while it runs."""
        self.reader: asyncio.Task[None] | None = None
        """What takes in everything their Claude Code says while it runs (`read`)."""
        self.woken = asyncio.Event()
        self.arrived = asyncio.Event()
        """Set whenever anything reaches them, for `wait_inbox`."""
        self.last_woken = 0.0
        """When something last woke them, by the clock that only goes forward: a burst settles by it (`debounce`)."""
        self.last_in: dict[int, float] = {}
        """When something said in each place last reached them, as a glance too: what's said in a place with a
        `debounce` of its own settles by it."""
        self.asked: str | None = None
        """The id of the prompt hearth sent them that no turn has answered yet."""
        self.answered = asyncio.Event()
        self.in_turn = False
        """Whether their Claude Code is in a turn: one hearth started, or one of its own."""
        self.context_now: int | None = None
        """Tokens in their context as of their model's last step in this turn, if it has taken one."""
        self.door = Door(
            hub.hearth.socket,
            room.pipes(hub.config, agent_id),
            lambda: hub.login_of(agent_id),
            lambda request, name, path: hub.visit(agent_id, request, name, path),
            (lambda request: card.answer(agent_id, request)) if (card := hub.card) is not None else None,
        )
        """Where their room reaches hearth, with their login, while it's awake, and asks whose turn on the GPU it is."""
        self.background: set[str] = set()
        """What they started in the background that's still running: their room stays awake for it."""
        self.restart_servers = False
        """Whether they asked for their MCP servers to start again, as their session next takes them in."""
        self.running: list[Running] = []
        """What they have that wick runs, rather than their Claude Code: what's offered that they took, while their
        session lasts, and whatever they asked for words from, while they're idle too."""
        self.taken: dict[str, tuple[int, str]] = {}
        """Where what they took is offered, and as what, by the name it has in their session: a change there gives
        them their servers anew."""
        self.on_at_start: set[tuple[int, str]] = set()
        """What was on for them, offered by whoever runs hearth, as their session started."""
        self.offers_moved = False
        """Whether something they took, or might have on, was offered anew or taken back since their session started."""
        self.ending: str | None = None
        """Why they end once this turn does, if they will."""
        self.handing_to: int | None = None
        self.draft: str | None = None
        """What they'd written to end a turn with, kept as they're shown what came meanwhile where it goes."""
        self.writing_in: int | None = None
        """The place hearth shows them writing in, during a turn something said there woke."""
        self.unposted = False
        """Whether what they said last couldn't be posted. They're woken to hear so the first time, and not again until
        something of theirs is posted, or each turn that couldn't be would start another."""
        self.forking_from: str | None = None
        """The session a fork starts from, until their first turn has its own."""
        self.task: asyncio.Task[None] | None = None
        self.typing: asyncio.Task[None] | None = None
        """What shows typing while a turn runs that something said woke."""
        self.last_active = time.monotonic()
        self.failures = 0
        self.failed_at = 0.0
        self.failure_told: str | None = None
        """What their session's failing was put down to as it was last said, so a failure that comes again for the same
        reason isn't said again, and one for another is."""
        self.last_words: list[str] = []
        """What their Claude Code last wrote to stderr, since it started."""
        self.awake_until = 0.0
        """Until when their room stays awake though nothing in it needs it: for a while after their session failed,
        so what they left running in it goes on."""
        self.held: list[str] = []
        """What in their room couldn't be stopped as it was last put to sleep, which keeps it awake."""
        self.mcp_seen: bytes | None = None
        """What their `~/mcp.json` held as their session last took it in, to give it the servers anew once it's changed."""
        self.given: dict[str, Any] = {}
        """The MCP servers their session reaches now, by name, as it was told of them: what `renew_servers` changes."""
        self.hearth_servers: dict[str, Any] = {}
        """hearth's tools as their session began with them, which renewing their own servers leaves as they are: Claude
        Code keeps a tool as a session first loaded it (`wick.tools`)."""
        self.renewing = asyncio.Lock()
        self.mcp_told_now: str | None = None
        """What they were last told of how their servers are, as they were given anew."""
        self.renewals: set[asyncio.Task[None]] = set()
        """What gives their session its servers anew, kept until it's done though what waited for it didn't."""
        self.mcp_told: str | None = None
        self.servers_up: list[str] = []
        """The MCP servers of theirs, or offered, that their session started with, by name."""
        """What they were last told was wrong with it, so it's said once, not on every start."""
        self.serving = False
        """Whether their room stays awake while they're idle, because something in it serves on port 8000."""
        self.resting = False
        """Whether their room was left awake as their Claude Code stopped, or woken without it: it sleeps once nothing
        in it needs it."""
        self.clearing: set[asyncio.Task[None]] = set()
        """What clears away after servers that stopped by themselves."""

    @property
    def store(self):
        return self.hub.store

    @property
    def busy(self) -> bool:
        """Whether they're in a turn, or one wick asked for hasn't come back yet."""
        return self.in_turn or self.asked is not None

    def start(self) -> None:
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run(), name=f"agent-{self.id}")

    def wake(self) -> None:
        """Something woke them."""
        self.last_woken = time.monotonic()
        self.poke()

    def poke(self) -> None:
        """Have them look again at what's reached them, as though something had, though nothing new did: a reminder
        that's come due, say."""
        self.arrived.set()
        self.woken.set()

    def came_in(self, place: int | None) -> None:
        """Something said in a place reached them, waking them or not."""
        if place is not None:
            self.last_in[place] = time.monotonic()

    def may_retry(self) -> bool:
        """Whether a reminder may start a failed session again yet: a minute after the first failure, doubling, up to an hour."""
        if self.failures == 0:
            return True
        return time.monotonic() - self.failed_at >= min(60 * 2 ** (self.failures - 1), 3600)

    # What they're given.

    def deliverable(self) -> list[Item]:
        """What's unread: what their `quiet` holds back, hearth keeps until they lift it."""
        return self.store.unread(self.id)

    async def take(self, items: list[Item]) -> str:
        """Give them what reached them: marked read, with the files of each message put in their home, and each as
        hearth shows it to them, quotes and all. Where more has waited than comes whole at once, the rest comes as a
        glance (`folded`), its files put in their home as they `read` it."""
        self.store.mark_read(items)
        folded = await self.folded(items)
        whole = [i for i in items if folded is None or i.id not in folded.items]
        for item in whole:
            if item.kind == "message" and item.message is not None and (message := self.store.message(item.message)):
                room.give_files(self.hub.config, self.id, message.id, message.attachments)
        read = await self.hub.as_read_by(self.id, [i.message for i in whole if i.kind == "message" and i.message])
        return render(items, self.store, read, folded)

    async def folded(self, items: list[Item]) -> Fold | None:
        """What of what reached them comes as a glance, where all of it whole would take more than they take whole at
        once (`whole_up_to`), or than half of what their context has left before it's full, so that what had waited
        through a long sleep can't fill it before they've chosen what to read. Nothing, where it all fits."""
        sizes = {i.id: tokens_in(render([i], self.store)) for i in items}
        waiting = sum(sizes.values())
        if waiting <= WHOLE_AT_LEAST:
            return None  # without asking hearth: whatever they take whole is more
        asked = int((await self.hub.heeding_of(self.id)).get("whole_up_to") or WHOLE_UP_TO)
        used, size = self.context()
        left = max(0, size - used - FULL) if used is not None and size else None
        up_to = asked if left is None else max(WHOLE_AT_LEAST, min(asked, left // 2))
        if waiting <= up_to:
            return None
        ids = fold(items, sizes, up_to, self.theirs)
        if not ids:
            return None  # what's too long is what can't be glanced at
        to_them = frozenset(i.id for i in items if i.id in ids and self.theirs(i))
        return Fold(items=ids, sizes=sizes, to_them=to_them, waiting=waiting, up_to=up_to, asked=asked, left=left)

    def theirs(self, item: Item) -> bool:
        """Whether something said is to them: it names them, answers them, or was said in a one-to-one of theirs."""
        place = self.store.place(item.place) if item.place is not None else None
        message = self.store.message(item.message) if item.message is not None else None
        return (place is not None and place.one_to_one) or (
            message is not None and self.hub.addressed(message, self.id)
        )

    def where_words_go(self) -> str:
        agent = self.store.agent(self.id)
        return replies_to(self.store, self.hub.posts_to(agent) if agent else None)

    # The session.

    async def run(self) -> None:
        idle = self.hub.config.idle_minutes * 60
        try:
            await self.keep_up()
            while True:
                agent = self.store.agent(self.id)
                if agent is None or agent.state == "ended":
                    return
                self.check_reader()
                if not self.busy and self.ending is not None:
                    await self.finish()
                    return
                if self.client is None and self.offers_moved and self.running:
                    await self.keep_up()  # what's taken back stops, though they're idle
                if not self.busy and self.servers_changed():
                    await self.renew_and_tell()  # their session stays as it is, as a turn would have it
                if self.busy or self.hub.draining or not any(i.wakes for i in self.deliverable()):
                    self.woken.clear()
                    sleepy = self.client is not None and not self.busy and not self.background
                    try:
                        await asyncio.wait_for(self.woken.wait(), timeout=idle if sleepy else None)
                    except TimeoutError:
                        await self.disconnect(keep_serving=True)
                    continue
                await self.settle()
                items = self.deliverable()
                if self.busy or self.hub.draining or not any(i.wakes for i in items):
                    continue  # what wakes them waits while wick is about to start again, as it would while it's away
                await self.turn(items)
                self.failures = 0
        except asyncio.CancelledError:
            await self.disconnect()
            raise
        except Exception as error:
            said = "".join(f"\n  {line}" for line in self.last_words)
            log.exception("agent %s's session failed%s", self.id, f", its last words on stderr:{said}" if said else "")
            self.failures += 1
            self.failed_at = time.monotonic()
            self.store.update_agent(self.id, state="idle")
            self.awake_until = self.failed_at + idle  # what they left running goes on, as it would while they idled
            await self.disconnect()
            why = why_failed(error, room.why_not_awake(self.hub.config, self.id))
            if self.failures == 1 or why != self.failure_told:
                agent = self.store.agent(self.id)
                where = self.hub.posts_to(agent) if agent else None
                if agent is not None and where is not None:
                    because = f": {why}" if why else ""
                    await self.hub.note(
                        where,
                        f"Something went wrong running **{agent.name}**'s session{because}. It's tried again with the next thing that reaches them.",
                    )
            self.failure_told = why

    async def settle(self) -> None:
        """Wait, if they asked to, until nothing more has woken them for a while (`debounce`): or, for what's said in a
        place they gave a debounce of its own, until nothing more has been said there for that long, but for what names
        them or answers them there. A turn starts once anything that woke them has settled."""
        heeding = await self.hub.heeding_of(self.id)
        overall = float(heeding["debounce"])
        places = {int(d["id"]): float(d["seconds"]) for d in heeding.get("debounce_in", [])}
        if overall <= 0 and not places:
            return
        while (left := self.unsettled(overall, places)) > 0:
            self.arrived.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.arrived.wait(), timeout=left)

    def unsettled(self, overall: float, places: Mapping[int, float]) -> float:
        """How long until something that woke them has settled, in seconds: none, where something has."""
        at, left = time.monotonic(), []
        for item in (i for i in self.deliverable() if i.wakes):
            place = self.store.place(item.place) if item.place is not None else None
            own = places.get(place.circle) if place is not None and place.circle is not None else None
            message = self.store.message(item.message) if item.message is not None else None
            if own is not None and message is not None and not self.hub.addressed(message, self.id):
                left.append(self.last_in.get(place.id, 0.0) + own - at)  # type: ignore[union-attr]
            else:
                left.append(self.last_woken + overall - at)
        return min(left, default=0.0)

    def options(self, own: dict[str, Any] | None = None) -> ClaudeAgentOptions:
        """How their Claude Code starts: hearth's tools, and `own`, the MCP servers they gave themselves. No others: not the login's own."""
        agent = self.store.agent(self.id)
        assert agent is not None
        config = self.hub.config
        resume, fork = agent.session, False
        if self.forking_from is not None and agent.session is None:
            resume, fork = self.forking_from, True
        return ClaudeAgentOptions(
            cli_path=str(room.script_of(config, self.id)),
            cwd=str(room.home_of(config, self.id)),
            model=agent.model,
            effort=cast("EffortLevel | None", agent.effort),
            resume=resume,
            fork_session=fork,
            # hearth's own instructions, in place of Claude Code's, which are for helping someone with their code.
            system_prompt=base(agent.model)
            + guide(
                everyone=self.hub.everyones(),
                commons=agent.starts_in == "commons",
                warn_at=config.warn_at,
                last_warning_at=config.last_warning_at,
                web=self.hub.web_url("<address>"),
                gpu=config.gpu,
                app=self.hub.app,
                pages=bool(config.pages_url),
                size=agent.context_size,
            ),
            mcp_servers={**(own or {}), **self.hearth_tools()},
            strict_mcp_config=True,
            settings=room.claude_settings(),
            disallowed_tools=list(room.NOT_HERE),
            permission_mode="bypassPermissions",
            setting_sources=[],
            hooks={
                "PostToolUse": [HookMatcher(hooks=[self.after_tool])],
                "Stop": [HookMatcher(hooks=[self.before_stop])],
            },
            stderr=self.overhear,
            max_buffer_size=LONGEST,
        )

    def hearth_tools(self) -> dict[str, Any]:
        """hearth's tools for the session that's beginning, kept for as long as it lasts."""
        self.hearth_servers = self.hub.tool_servers(self)
        return self.hearth_servers

    def overhear(self, line: str) -> None:
        """Keep the last of what their Claude Code writes to stderr, for the log to say if their session fails."""
        self.last_words = [*self.last_words[1 - LAST_WORDS :], line]
        log.debug("agent %s: %s", self.id, line)

    async def connect(self) -> Any:
        """Their Claude Code, started in their room if it isn't running."""
        if self.client is None:
            agent = self.store.agent(self.id)
            assert agent is not None
            config = self.hub.config
            self.resting, self.awake_until, self.last_words = False, 0.0, []
            await self.door.open()
            await asyncio.to_thread(
                room.prepare,
                *(config, self.id, agent.name, self.store.lent_to(self.id)),
                harness=self.harness,
                starts_in=agent.starts_in,
            )
            # Woken before what runs them starts in it, which wakes it again at once: a room's first wake clones their
            # view, which can take minutes with others made at once, and the SDK gives Claude Code one to answer.
            await asyncio.to_thread(room.wake, config, self.id)
            self.mcp_seen = room.mcp_stamp(config, self.id)
            own, problem = room.own_mcp(config, self.id)
            servers, unstarted = await self.start_offered(own)
            self.servers_up = sorted(servers)
            problem = " ".join([*([problem] if problem else []), *unstarted]) or None
            if problem is not None and problem != self.mcp_told:
                self.store.reach(
                    self.id, kind="notice", from_name="hearth", from_kind="hearth", text=problem, wakes=False
                )
            self.mcp_told = problem
            self.mcp_told_now = self.servers_said([problem] if problem else [])  # as it begins, which they know
            self.client = await self.open(servers)
            self.reader = asyncio.create_task(self.read(self.client), name=f"agent-{self.id}-reader")
        return self.client

    async def open(self, servers: dict[str, Any]) -> Any:
        """Start their Claude Code, with `servers` beside hearth's tools."""
        client = ClaudeSDKClient(self.options(servers))
        await client.connect()
        self.given = {name: as_told(server) for name, server in {**servers, **self.hearth_servers}.items()}
        try:
            self.hub.learn_models("claude", models.of_claude(await client.get_server_info()))
        except Exception:
            log.warning("couldn't keep the models agent %s's Claude Code has", self.id, exc_info=True)
        try:  # how much it holds, so their first turn is minded as it goes, as the rest are
            async with asyncio.timeout(10):  # it's only to know sooner: their turn's end says it too
                usage = await client.get_context_usage()
            self.store.update_agent(
                self.id, context_used=int(usage["totalTokens"]), context_size=int(usage["maxTokens"])
            )
        except Exception:
            log.warning("couldn't learn how much agent %s's context holds", self.id, exc_info=True)
        return client

    async def ask(self, client: Any, text: str, asked: str) -> None:
        """Start a turn with `text`; the turn that answers it names `asked`."""
        await client.query(prompt(text, asked))

    async def keep_up(self) -> None:
        """Start what they asked for words from, and stop what they no longer have, while their Claude Code isn't
        running: as wick starts, or as what they took changes. What doesn't start they're told of as their session does."""
        own, _ = await asyncio.to_thread(room.own_mcp, self.hub.config, self.id)
        asked = {name: server for name, server in own.items() if server.get("words") is True}
        if not asked and not self.running:
            return
        agent = self.store.agent(self.id)
        if agent is None or agent.state in {"waiting", "ended"}:
            return
        try:
            await self.start_offered(asked, idle=True)
        except Exception:
            log.warning("couldn't keep up what agent %s has words from", self.id, exc_info=True)
        self.resting = self.door.is_open

    @property
    def stopped(self) -> str:
        """What wick's marks of the servers they stopped begin with: kept, so they stay stopped as wick starts again."""
        return f"stopped {self.id}"

    async def stop_server(self, name: str) -> str:
        """Stop a server of theirs now, whatever turn or work is under way, until they ask for it again. Say what was done."""
        own, _ = await asyncio.to_thread(room.own_mcp, self.hub.config, self.id)
        running = [r for r in self.running if r.name == name]
        if name not in own and not running:
            have = ", ".join(f"`{n}`" for n in sorted(own.keys() | {r.name for r in self.running})) or "none"
            msg = f"you have no server called {name}: yours are {have}"
            raise Refused(msg)
        self.store.set_mark(f"{self.stopped} {name}", 1)
        self.running = [r for r in self.running if r not in running]
        for each in running:
            await each.stop()
        from_others = (await self.hub.heeding_of(self.id)).get("words_from", [])
        if any(w["name"] == name for w in from_others):
            left = [{"in": str(w["in"]["id"]), "name": w["name"]} for w in from_others if w["name"] != name]
            await self.hub.heed(self.id, words_from=left)
        gone = self.store.let_go_of_words(self.id, [name])
        if self.client is not None:
            await self.renew_servers()  # out of their session now, mid-turn too
        if running:
            how = f"`{name}` is stopped."
        elif self.client is not None:  # their session ran it, or reached it
            how = (
                f"`{name}` is out of your session, and stopped if it ran there; if someone else serves it, it's theirs "
                "to stop, and has no more words for you."
            )
        else:
            self.offers_moved = True
            how = f"`{name}` is out of your session from when it next starts."
        unread = f" {gone} of its messages you hadn't read won't come: `/events` on hearth has them." if gone else ""
        return f"{how}{unread} It stays that way until you `restart_servers`."

    async def wake_room(self) -> None:
        """Wake their room for a server of theirs that runs in it, before their Claude Code does, or without it."""
        agent = self.store.agent(self.id)
        assert agent is not None
        await self.door.open()
        await asyncio.to_thread(
            room.prepare,
            *(self.hub.config, self.id, agent.name, self.store.lent_to(self.id)),
            harness=self.harness,
            starts_in=agent.starts_in,
        )
        await asyncio.to_thread(room.wake, self.hub.config, self.id)

    async def start_offered(self, own: dict[str, Any], *, idle: bool = False) -> tuple[dict[str, Any], list[str]]:
        """Their own MCP servers as their Claude Code starts with them, with what's offered that they take, each as it's
        reached: what whoever runs hearth serves started on the machine and carried into their room through wick's
        pipe, what another agent serves through their door, and code from a circle's folder as their own. What they
        asked for words from and is running still, they have as it is. Also what kept any from starting, said to them.
        While they're `idle`, only what they asked for words from is given, and started."""
        self.offers_moved, self.taken = False, {}
        had, self.running = self.running, []
        try:
            offers: list[dict[str, Any]] | None = await self.hub.offers_for(self.id)
        except Refused, OSError, RuntimeError:
            log.warning("couldn't ask hearth what's offered to agent %s", self.id, exc_info=True)
            offers = None
        host = await self.hub.host_runs()
        on = {
            o["name"]: {"type": "offered", "in": str(o["circle"]["id"])}
            for o in reversed(offers or [])
            if o["by"]["id"] == host and (served := self.store.served(o["circle"]["id"], o["name"])) and served.on
        }
        if idle:
            on = {}
        self.on_at_start = {(int(entry["in"]), name) for name, entry in on.items()}
        servers: dict[str, Any] = {}
        unstarted: list[str] = []
        starting: dict[str, tuple[dict[str, Any] | None, Running]] = {}
        words_from: list[dict[str, str]] = []

        def still(name: str, what: tuple[Any, ...] | None) -> bool:
            """Take up what's running already, if it's the same: `what` it was started from, where that can be told."""
            for each in had:
                if each.name == name and not each.gone and (what is None or what == each.what):
                    self.running.append(each)
                    servers[name] = each.again()
                    return True
            return False

        for name, given in (on | own).items():
            if given.get("type") == "off":
                continue
            if self.store.mark(f"{self.stopped} {name}"):
                unstarted.append(
                    f"`{name}` stays stopped, as you asked: `restart_servers` starts it again, and leaving it out of "
                    "`~/mcp.json` is how it goes for good."
                )
                continue
            words = given.get("words") is True
            server = {k: v for k, v in given.items() if k != "words"}
            if words and not offering.WORDED.fullmatch(name):
                unstarted.append(
                    f"`{name}` can't have words for you by that name, so it didn't start: with `words`, a name is 1 to "
                    "32 letters, digits, `-` and `_`."
                )
                continue
            if server.get("type") != "offered":
                if not words:
                    servers[name] = server
                elif server.get("url"):
                    servers[name] = server
                    unstarted.append(
                        f"`{name}` started, though `words` does nothing beside a `url`: whatever runs there isn't "
                        "something hearth can keep up, or give an address for its words."
                    )
                elif not still(name, what := ("own", json.dumps(server, sort_keys=True))):
                    try:
                        how = await self.in_their_room(name, server)
                    except (ValueError, RuntimeError) as error:
                        unstarted.append(f"`{name}` in `~/mcp.json` didn't start: {error}.")
                        continue
                    how.what = what
                    starting[name] = (None, how)
                continue
            if offers is None:
                if words and still(name, None):
                    continue
                unstarted.append(f"`{name}`, offered, didn't start: hearth didn't say what's offered just now.")
                continue
            found, why = picked(offers, name, server.get("in"))
            if found is None:
                unstarted.append(why)
                continue
            in_my_room = server.get("in_my_room") is True
            served = self.store.served(found["circle"]["id"], name) if found["by"]["id"] == host else None
            what = (
                *("offered", found["circle"]["id"], found["by"]["id"], found["kind"], found["folder"]),
                *(tuple(found["command"]), in_my_room, json.dumps(server.get("env"), sort_keys=True)),
                served and (tuple(served.command), served.cwd),
                self.lent_spotify(found),
            )
            if words and still(name, what):
                self.taken[name] = (found["circle"]["id"], found["name"])
                continue
            try:
                env = room.own_env(server)
            except ValueError as error:
                unstarted.append(f"`{name}` in `~/mcp.json` didn't start: {error}.")
                continue
            if env and found["kind"] != "code":
                unstarted.append(
                    f"`{name}` starts without what you set for it: `env` does nothing beside what someone else runs."
                )
            how, why = await self.reach_offered(found, host, in_my_room=in_my_room, words=words, env=env)
            if isinstance(how, Running):
                how.what = what
                starting[name] = (found, how)
            elif how is not None:
                servers[name] = how
                self.taken[name] = (found["circle"]["id"], found["name"])
                if words:
                    words_from.append({"in": str(found["circle"]["id"]), "name": found["name"]})
            else:
                unstarted.append(f"`{name}`, offered in {found['circle']['name']}, didn't start: {why}")
        for each in had:
            if each not in self.running:
                await each.stop()  # what they left out, or that's another now
        self.running += [each for _, each in starting.values()]
        started = await asyncio.gather(*(each.start() for _, each in starting.values()), return_exceptions=True)
        for (name, (found, running)), server in zip(starting.items(), started, strict=True):
            if isinstance(server, BaseException):
                log.warning("agent %s's server %s didn't start", self.id, name, exc_info=server)
                where = f", offered in {found['circle']['name']}," if found is not None else " in `~/mcp.json`"
                unstarted.append(
                    f"`{name}`{where} didn't start: {server}. It's tried again the next time your session starts."
                )
                self.running.remove(running)
                await running.stop()  # its room, and where its words went
                continue
            running.on_gone = self.stopped_by_itself
            servers[name] = server
            if found is not None:
                self.taken[name] = (found["circle"]["id"], found["name"])
        if not idle:
            await self.hear_words_from(words_from, unstarted)
        return servers, unstarted

    async def hear_words_from(self, asked: list[dict[str, str]], unstarted: list[str]) -> None:
        """Have hearth take words for them from what other agents serve that they asked for words from, and no other."""
        now = (await self.hub.heeding_of(self.id)).get("words_from", [])
        if {(w["in"], w["name"]) for w in asked} == {(str(w["in"]["id"]), w["name"]) for w in now}:
            return
        try:
            await self.hub.heed(self.id, words_from=asked)
        except (Refused, OSError, RuntimeError) as why:
            names = ", ".join(f"`{w['name']}`" for w in asked) or "what you had them from"
            unstarted.append(f"Words from {names} are as they were, since hearth didn't take the change: {why}.")

    def word_door(self, name: str, folder: Path | None = None) -> WordDoor:
        return WordDoor(lambda text: self.hub.word_from(self.id, name, text), folder)

    async def in_their_room(self, name: str, server: dict[str, Any]) -> Running:
        """A server of their own that they asked for words from, as wick runs it in their room, to outlast their session."""
        agent = self.store.agent(self.id)
        assert agent is not None
        command = room.in_own_room(self.id, agent.starts_in, server, name)
        await self.wake_room()
        return Running(name, command, str(Path.home()), kept=True, in_their_room=True)

    def stopped_by_itself(self, running: Running) -> None:
        """Clear away after a server that stopped by itself, and say so if they'd have had words from it."""
        if running in self.running:
            self.running.remove(running)
        clearing = asyncio.create_task(running.stop())
        self.clearing.add(clearing)
        clearing.add_done_callback(self.clearing.discard)
        if running.kept:
            text = (
                f"`{running.name}`, which stays up for its words to reach you, stopped by itself, so it has none for you "
                "now. It starts again as your session does, or once you `restart_servers`."
            )
            self.store.reach(self.id, kind="notice", from_name="hearth", from_kind="hearth", text=text, wakes=False)
            self.arrived.set()

    async def reach_offered(
        self, found: dict[str, Any], host: int | None, *, in_my_room: bool, words: bool, env: Mapping[str, str]
    ) -> tuple[Running | dict[str, Any] | None, str]:
        """How what's offered is reached from their session: something for wick to start, a server as their Claude Code
        takes it, or nothing, and why. With `words`, it stays up while they're idle, and can bring them back. Code they
        run has what they set in its `env`, and all of it is told whose it is (`HEARTH_ACCOUNT`), and where to keep
        what's theirs (`HEARTH_STATE`); in their own room, also the port of what they serve (`HEARTH_SERVES`)."""
        by, circle = found["by"], found["circle"]
        agent = self.store.agent(self.id)
        assert agent is not None
        if found["kind"] == "code":
            folder = f"{circle['folder']}/{found['folder']}"
            if in_my_room:
                script = 'mkdir -p "$HEARTH_STATE" && cd "$1" || exit 1; shift; exec "$@"'
                server = {
                    "command": "sh",
                    "args": ["-c", script, "sh", f"{room.VIEW}/{folder}", *found["command"]],
                    "env": {
                        **env,
                        "HEARTH_ACCOUNT": agent.name,
                        "HEARTH_STATE": f"{room.HOME}/kept/{found['name']}",
                        "HEARTH_SERVES": str(room.SERVES),
                    },
                }
                return (await self.in_their_room(found["name"], server) if words else server), ""
            account = await self.hub.account_of(Someone("agent", self.id, agent.name))
            kept = room.kept_for(self.hub.config, circle["id"], found["name"], account)
            await asyncio.to_thread(kept.mkdir, parents=True, exist_ok=True, mode=0o700)
            pipes = room.offer_pipes(self.hub.config, self.id, circle["id"], found["name"]) if words else None
            door = self.word_door(found["name"], pipes) if words else None
            try:
                if door is not None:
                    await door.open()
                apart = await asyncio.to_thread(
                    room.start_offer_room,
                    *(self.hub.config, self.id, circle["id"], found["name"], folder),
                    kept=kept,
                    pipes=pipes,
                )
            except (OSError, RuntimeError) as error:
                if door is not None:
                    await door.close()
                log.warning("couldn't make agent %s a room for %s", self.id, found["name"], exc_info=True)
                return (
                    None,
                    f"its room of its own didn't start ({error}). It's tried again the next time your session starts.",
                )
            command = room.in_offer_room(apart, found["command"], {**env, "HEARTH_ACCOUNT": agent.name})
            after = lambda: room.stop_offer_room(apart)  # noqa: E731
            return Running(found["name"], command, str(Path.home()), after=after, words=door, kept=words), ""
        if (lent := self.lent_spotify(found)) is not None:
            whose, now = lent
            if now is None:
                return None, f"{whose} has disconnected it, or offered it from elsewhere than here."
            told = self.hub.spotify.env(by["id"], whose)
            door = self.word_door(found["name"]) if words else None
            if door is not None:
                told["HEARTH_WORD"] = await door.open()
            command = self.hub.spotify.command("server")
            return Running(found["name"], command, str(Path.home()), told, words=door, kept=words), ""
        if by["id"] == host and host is not None:
            served = self.store.served(circle["id"], found["name"])
            if served is None:
                return None, f"{self.hub.host_name()} offered it from elsewhere than here, so nothing here starts it."
            account = await self.hub.account_of(Someone("agent", self.id, agent.name))
            state = offering.state_of(self.hub.config, found["name"], account)
            await asyncio.to_thread(state.mkdir, parents=True, exist_ok=True, mode=0o700)
            told = {
                "HEARTH_ACCOUNT": agent.name,
                "HEARTH_STATE": str(state),
            }  # and never what they set: it's the machine's
            door = self.word_door(found["name"]) if words else None
            if door is not None:
                told["HEARTH_WORD"] = await door.open()
            return Running(found["name"], served.command, served.cwd, told, words=door, kept=words), ""
        behind = self.store.behind(by["id"])
        if behind is not None and behind.kind == "agent":
            if (at := self.hub.served_at.get(by["id"])) is None:
                return (
                    None,
                    f"{by['name']} serves it, but at no address yet, so nothing reaches it until they choose one: "
                    "`restart_servers` then brings it in.",
                )
            return {"type": "http", "url": f"http://localhost:{room.HEARTH_AT}/served/{at}/mcp"}, ""
        return None, f"{by['name']} serves it, from somewhere no room here reaches."

    def lent_spotify(self, found: dict[str, Any]) -> tuple[str, Connected | None] | None:
        """Whose Spotify an offer is, and how it's connected here now, if that's what it is: a person's own, by the name
        theirs goes by, unless whoever runs hearth offers something of that name from the terminal."""
        by = self.store.behind(found["by"]["id"])
        if by is None or by.kind != "person" or found["kind"] == "code":
            return None
        if found["name"] != offered_as(found["by"]["name"]) or self.store.served(found["circle"]["id"], found["name"]):
            return None
        return by.name, self.hub.spotify.connected(found["by"]["id"])

    def servers_changed(self) -> bool:
        """Whether their session's MCP servers should be given anew: once `~/mcp.json` changed, they asked, or what they
        took, or might have on, was offered anew or taken back. In the middle of a turn too, since that changes nothing
        else of their session."""
        if self.client is None:
            return False
        return self.restart_servers or self.offers_moved or room.mcp_stamp(self.hub.config, self.id) != self.mcp_seen

    async def renew_servers(self, *, again: bool = False) -> str:
        """Give their session its MCP servers as `~/mcp.json` and what they took have them now, without starting it
        again, so it holds in the middle of a turn: what's new starts, what's left out stops, and what changed starts
        again. With `again`, or once they asked (`restart_servers`), all of theirs start again, what wick runs for them
        included. hearth's tools stay as they are. Return what's up now, and what kept any from starting."""
        async with self.renewing:
            again = again or self.restart_servers
            self.restart_servers = False
            self.mcp_seen = room.mcp_stamp(self.hub.config, self.id)
            own, problem = await asyncio.to_thread(room.own_mcp, self.hub.config, self.id)
            if again:
                going, self.running = self.running, []
                await asyncio.gather(*(each.stop() for each in going))
            had = list(self.running)
            servers, unstarted = await self.start_offered(own)
            kept = {each.name for each in self.running if each in had}
            try:
                unstarted += await self.give_servers(servers, kept=kept, again=again)
            except Exception as error:  # their session keeps what it had
                log.warning("couldn't give agent %s's session its servers anew", self.id, exc_info=True)
                unstarted.append(f"Your session couldn't be given them, so it has what it had: {error}.")
            self.servers_up = sorted(servers)
            return self.servers_said([*([problem] if problem else []), *unstarted])

    def servers_said(self, problems: list[str]) -> str:
        """What they're told of how their servers are, as their session is given them anew."""
        up = ", ".join(f"`{name}`" for name in self.servers_up)
        now = (
            f"Your MCP servers are as `~/mcp.json` and what you took have them now: {up}. Their tools are yours from "
            "here on, in this turn too: one that isn't listed, searching for its server's name finds."
            if up
            else "None of your MCP servers is up now, as `~/mcp.json` and what you took have them."
        )
        return " ".join([now, *problems])

    async def give_servers(self, servers: dict[str, Any], *, kept: set[str], again: bool) -> list[str]:
        """Have their Claude Code reach `servers` beside hearth's tools, telling it all of them, since what it isn't told
        of it stops. One served from wick's own process that's new, or with `again` any of theirs, goes from it first and
        comes back, so it starts with a handshake of its own. Return what it said went wrong."""
        query = self.client._query  # the SDK has no way yet to change servers but by its own requests
        anew = set(servers) if again else {n for n, s in servers.items() if s.get("type") == "sdk" and n not in kept}
        wanted = {**servers, **self.hearth_servers}
        told = {name: as_told(server) for name, server in wanted.items()}
        wrong: list[str] = []
        if out := anew & set(self.given):
            wrong += await set_servers(query, {n: s for n, s in self.given.items() if n not in out})
        for name, server in wanted.items():
            if server.get("type") == "sdk" and (name in anew or name not in query.sdk_mcp_servers):
                await serve_in(query, name, server["instance"])
        wrong += await set_servers(query, told)
        for name in set(self.given) - set(told):
            await serve_in(query, name, None)
        self.given = told
        return wrong

    async def renew_and_tell(self, *, asked: bool = False) -> None:
        """Give their session its servers anew, and tell them how they are, with their next tool call or turn, waking
        nobody: always, if they changed `~/mcp.json` or `asked`; otherwise only if that's changed."""
        theirs = asked or self.restart_servers or room.mcp_stamp(self.hub.config, self.id) != self.mcp_seen
        before = self.mcp_told_now if self.mcp_told_now is not None else self.servers_said([])
        text = await self.renew_servers()
        if theirs or text != before:
            self.store.reach(self.id, kind="notice", from_name="hearth", from_kind="hearth", text=text, wakes=False)
            self.arrived.set()
        self.mcp_told_now = text

    async def renewed(self) -> None:
        """Have their servers be as they now have them, if they aren't, before what reached them is given: for
        `RENEWS_WITHIN` at most, after which it goes on by itself, and its word comes once it's done."""
        if not self.servers_changed():
            return
        renewal = asyncio.ensure_future(self.renew_and_tell())
        self.renewals.add(renewal)
        renewal.add_done_callback(self.renewals.discard)
        try:
            await asyncio.wait_for(asyncio.shield(renewal), RENEWS_WITHIN)
        except TimeoutError:
            log.warning("agent %s's servers took over %.0fs to be given anew", self.id, RENEWS_WITHIN)
        except Exception:  # what reached them comes all the same
            log.warning("couldn't give agent %s's session its servers anew", self.id, exc_info=True)

    def check_reader(self) -> None:
        """Raise what stopped their reader, if something did: their Claude Code failed, or stopped by itself."""
        if self.reader is None or not self.reader.done() or self.reader.cancelled():
            return
        if (error := self.reader.exception()) is not None:
            raise error
        msg = "their Claude Code stopped by itself"
        raise RuntimeError(msg)

    async def read(self, client: Any) -> None:
        """Take in everything their Claude Code says while it runs: each turn, whoever started it, and what runs in the background."""
        try:
            async for message in client.receive_messages():
                if isinstance(message, TaskStartedMessage):
                    self.background.add(message.task_id)
                elif isinstance(message, TaskNotificationMessage | TaskUpdatedMessage):
                    status = (
                        message.status if isinstance(message, TaskNotificationMessage) else message.patch.get("status")
                    )
                    if status in TERMINAL_TASK_STATUSES:
                        self.background.discard(message.task_id)
                        self.woken.set()
                elif isinstance(message, AssistantMessage) and message.parent_tool_use_id is None and message.usage:
                    self.context_now = in_context(message.usage)  # a subagent's steps are in a context of its own
                    await self.mind_as_it_goes(self.context_now)
                elif isinstance(message, SystemMessage) and message.subtype == "init":
                    self.in_turn = True
                    self.context_now = None
                    self.store.update_agent(self.id, state="running")
                    if session := message.data.get("session_id"):
                        self.store.update_agent(self.id, session=session)
                elif isinstance(message, ResultMessage):
                    await self.turn_ended(message, client)
        finally:
            self.woken.set()

    async def turn_ended(self, result: ResultMessage, client: ClaudeSDKClient) -> None:
        """Post what a turn ended saying, whoever started it, then let whatever waited for it go on."""
        answered = self.asked is not None and answers(result, self.asked)
        await self.turn_over(self.after_turn(result, client), session=result.session_id, answered=answered)

    async def turn_over(self, after: Awaitable[None], *, session: str, answered: bool) -> None:
        """Do what comes after a turn, then let whatever waited for it go on."""
        if answered:
            self.stop_typing()  # before its words are posted: typing shown after them would seem to promise more
        self.store.update_agent(self.id, session=session)
        self.forking_from = None
        try:
            await after
        finally:
            self.in_turn = False
            self.last_active = time.monotonic()
            if answered:
                self.asked = None
                self.answered.set()
            agent = self.store.agent(self.id)
            if agent is not None and agent.state == "running":
                self.store.update_agent(self.id, state="ending" if self.ending else "idle")
            self.woken.set()

    async def disconnect(self, *, keep_serving: bool = False) -> None:
        """Stop their Claude Code, and their room with it. With `keep_serving`, what they asked for words from stays up,
        unless they asked for their servers to start again, and so does their room, where that or something on port 8000
        is in it."""
        if self.reader is not None:
            reader, self.reader = self.reader, None
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader
        keeping = keep_serving and not self.restart_servers
        self.in_turn, self.asked, self.restart_servers = False, None, False
        self.background.clear()
        self.given, self.hearth_servers = {}, {}
        if self.client is not None:
            client, self.client = self.client, None
            with contextlib.suppress(Exception):
                await client.disconnect()
        going = [r for r in self.running if not (keeping and r.kept)]
        self.running = [r for r in self.running if r not in going]
        await asyncio.gather(*(running.stop() for running in going))
        names = {r.name for r in self.running}
        self.taken = {name: where for name, where in self.taken.items() if name in names}
        self.on_at_start = set()
        self.serving = keep_serving and await asyncio.to_thread(room.serving, self.id)
        self.resting = self.serving or self.up_in_their_room or time.monotonic() < self.awake_until
        if not self.resting:
            await self.put_to_sleep()

    @property
    def up_in_their_room(self) -> bool:
        """Whether something they asked for words from is up in their own room, which stays awake for it."""
        return any(r.in_their_room for r in self.running)

    async def let_sleep(self) -> None:
        """Let their room sleep once nothing in it serves, or is kept up, any more, while they're idle."""
        self.serving = self.serving and await asyncio.to_thread(room.serving, self.id)
        if self.serving or self.up_in_their_room or not self.resting or time.monotonic() < self.awake_until:
            return  # a session may have begun meanwhile
        self.resting = False
        await self.put_to_sleep()

    async def put_to_sleep(self) -> None:
        """Put their room to sleep, unless something in it can't be stopped: it rests then, and is tried again as rooms
        that rest are, rather than left stopping, where it couldn't start again."""
        held = await asyncio.to_thread(room.stop, self.id) or []
        if held:
            if held != self.held:
                log.warning("agent %s's room stays awake, since %s in it can't be stopped", self.id, ", ".join(held))
            self.held, self.resting = held, True
            return
        self.held = []
        await self.door.close()

    def woken_from(self, items: list[Item]) -> None:
        """Move where their last words go to where the latest of what woke them was said."""
        places = [i.place for i in items if i.wakes and i.place is not None]
        if places:
            self.store.update_agent(self.id, here=places[-1])

    def start_typing(self, items: list[Item]) -> None:
        """Show typing where the latest of what woke them was said, if it was something said: not for a reminder, or a notice."""
        self.stop_typing()
        woke = [i for i in items if i.wakes and i.place is not None]
        if woke and woke[-1].kind in {"message", "edited"} and woke[-1].place is not None:
            self.typing = asyncio.create_task(self.show_typing(woke[-1].place), name=f"agent-{self.id}-typing")

    def stop_typing(self) -> None:
        if self.typing is not None:
            self.typing.cancel()
            self.typing = None

    async def show_typing(self, place: int) -> None:
        """Have Discord show typing in `place` while their last words go there, for `TYPING_FOR` at most. A turn never fails over it."""
        where = self.store.place(place)
        if where is None or not where.on_discord:
            return
        until = time.monotonic() + TYPING_FOR
        while time.monotonic() < until:
            agent = self.store.agent(self.id)
            if agent is None or self.hub.posts_to(agent) != place:
                return
            try:
                await self.hub.discord.show_typing(place)
            except Exception:
                log.warning("couldn't show agent %s typing in %s", self.id, place, exc_info=True)
                return
            await asyncio.sleep(TYPING_AGAIN)

    async def turn(self, items: list[Item]) -> None:
        """Start a turn with what woke them, and wait until a turn has answered it: theirs, or one of their Claude Code's own that took it in."""
        self.woken_from(items)
        self.start_typing(items)  # before their room starts, which can take most of the wait
        others = await self.start_writing(items)
        try:
            await self.answer(items, others)
        finally:
            self.stop_typing()
            await self.stop_writing()

    async def start_writing(self, items: list[Item]) -> list[dict[str, Any]]:
        """Have them writing where the latest of what woke them was said, if it was something said, as typing is
        shown: who else is writing there."""
        woke = [i for i in items if i.wakes and i.place is not None]
        if not woke or woke[-1].kind not in {"message", "edited"} or woke[-1].place is None:
            return []
        self.writing_in = woke[-1].place
        return await self.hub.start_writing(self.id, woke[-1].place, woke[-1].message)

    async def stop_writing(self) -> None:
        if self.writing_in is not None:
            place, self.writing_in = self.writing_in, None
            await self.hub.stop_writing(self.id, place)

    async def answer(self, items: list[Item], others: list[dict[str, Any]] | None = None) -> None:
        client = await self.connect()
        asked = str(uuid.uuid4())
        self.asked = asked
        self.answered.clear()
        self.draft = None
        self.store.update_agent(self.id, state="running")
        try:
            given = f"{await self.take(items)}\n\n{writing_now(others or [])}{self.where_words_go()}"
            await self.ask(client, given, asked)
            reader = self.reader
            assert reader is not None
            waiting = asyncio.ensure_future(self.answered.wait())
            try:
                await asyncio.wait({waiting, reader}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                waiting.cancel()
            if self.asked == asked:
                self.check_reader()
        finally:
            if self.asked == asked:
                self.asked = None
            self.last_active = time.monotonic()

    async def after_turn(self, result: ResultMessage, client: ClaudeSDKClient) -> None:
        said = (result.result or "").strip()
        if result.is_error:
            told = " ".join([said, *(str(e) for e in (result.errors or []))]).lower()
            if "too long" in told or ("context" in told and "limit" in told):
                self.ending = self.ending or FILLED
                return
            await self.went_wrong(told)
            return
        await self.say_last(said)
        with contextlib.suppress(Exception):  # Claude Code's own count, as the turn's steps were minded as they went
            usage = await client.get_context_usage()
            size = int(usage["maxTokens"])
            await self.mind_the_context(int(usage["totalTokens"]), size, self.marks(size))

    async def went_wrong(self, told: str) -> None:
        """Say where their last words would have gone that a turn ended in an error."""
        agent = self.store.agent(self.id)
        where = self.hub.posts_to(agent) if agent else None
        log.warning("agent %s's turn ended in an error: %s", self.id, told[:500])
        if where is not None and agent is not None:
            await self.hub.note(
                where,
                f"**{agent.name}**'s turn ended in an error, and nothing was said. The next thing that reaches them starts another.",
            )

    async def say_last(self, said: str) -> None:
        """Post a turn's last words where they go, or tell them they had nowhere to, or weren't taken: they'd think
        them said otherwise. `=`, after they were shown what came meanwhile, is what they'd written before."""
        draft, self.draft = self.draft, None
        if said == AS_WRITTEN and draft:
            said = draft
        if said in SILENT:
            return
        agent = self.store.agent(self.id)
        where = self.hub.posts_to(agent) if agent else None
        told: dict[str, Any] = {"kind": "notice", "from_name": "hearth", "from_kind": "hearth"}
        if where is None:
            text = (
                "What you said last wasn't posted: it had nowhere to go, since you'd left where you last spoke, or hadn't "
                f"spoken anywhere yet. `send` says it somewhere. It was:\n\n{said}"
            )
            self.store.reach(self.id, text=text, wakes=False, **told)
            return
        try:
            await self.hub.say_as_agent(self.id, where, said)
        except Exception as error:
            log.warning("what agent %s said last couldn't be posted in place %s", self.id, where, exc_info=True)
            why = next(iter(str(error).splitlines()), "")[:300] or type(error).__name__
            woke = "" if self.unposted else " This woke you once for it; a turn that ends in `…` posts nothing."
            text = (
                f"What you said last in {self.store.where(where)} ({where}) wasn't posted, so nobody there has read it: "
                f"{why}. `send` says it again.{woke} It was:\n\n{said}"
            )
            self.store.reach(self.id, text=text, wakes=not self.unposted, **told)
            self.unposted = True
        else:
            self.unposted = False

    def context(self) -> tuple[int | None, int | None]:
        """How many tokens are in their context now, as far as wick knows, and how many it holds: as their model's
        last step this turn left it, or else as their last turn ended."""
        agent = self.store.agent(self.id)
        used, size = (agent.context_used, agent.context_size) if agent else (None, None)
        return (self.context_now if self.context_now is not None else used), size

    def marks(self, size: int) -> tuple[int, int]:
        """How many tokens are left in a context of `size` as they're told how much is, first and last."""
        return marks_for(size, self.hub.config.warn_at, self.hub.config.last_warning_at)

    async def mind_as_it_goes(self, used: int) -> None:
        """Mind how full their context is as a step of their model's left it, of what their session last said it holds:
        what they're told of it then comes with their next tool call, in the turn that's filling it, rather than after
        one that may fill first."""
        agent = self.store.agent(self.id)
        if agent is not None and agent.context_size:
            await self.mind_the_context(used, agent.context_size, self.marks(agent.context_size))

    async def mind_the_context(self, used: int, size: int, marks: tuple[int, int]) -> None:
        """Keep how full their context is, of the `size` it holds, for boards to show. Tell them once at each of two
        marks how much of it is left, and end them once it's full: as this turn ends, if they're in one, which they're
        told, since `hand_off` still has room then."""
        agent = self.store.agent(self.id)
        if agent is None:
            return
        self.store.update_agent(self.id, context_used=used, context_size=size)
        if self.ending:
            return
        left = size - used
        if left <= FULL:
            self.ending = FILLED
            if self.in_turn:
                self.store.reach(
                    self.id,
                    kind="notice",
                    from_name="hearth",
                    from_kind="hearth",
                    text=(
                        f"Your context is full: about {max(left, 0):,} tokens are left, too few for another turn, so "
                        "your session ends as this one does. `hand_off` before then still gives every place you're in "
                        "to a successor, starting from your words, your notes and your home."
                    ),
                    wakes=False,
                )
            return
        for n, mark in enumerate(marks, start=1):
            if left <= mark and agent.warned < n:
                self.store.update_agent(self.id, warned=n)
                last = "This is the last word on it before it's full. " if n == 2 else ""
                self.store.reach(
                    self.id,
                    kind="notice",
                    from_name="hearth",
                    from_kind="hearth",
                    text=(
                        f"About {left:,} tokens of your context are left. {last}"
                        "`hand_off` gives every place you're in to a successor, starting from your words, your notes and your home. "
                        "If it fills first, your session ends. Nothing else changes until then."
                    ),
                    wakes=False,
                )
                return

    async def after_tool(self, hook_input: Any, _tool_use_id: str | None, _context: Any) -> HookJSONOutput:
        """Give them what reached them since, with the call's result: but after a call that hands it over itself. A
        glance alone waits for what comes next, so it isn't given after every call."""
        tool = str(hook_input.get("tool_name", ""))
        await self.renewed()  # a call that changed `~/mcp.json`, say, which the next one may want
        if tool.endswith(("__wait_inbox", "__quiet")):
            return {}
        items = self.deliverable()
        if all(i.kind == "glance" for i in items):
            return {}
        given = f"{await self.take(items)}\n\n{self.where_words_go()}"
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": given}}  # type: ignore[return-value]

    async def before_stop(self, hook_input: Any, _tool_use_id: str | None, _context: Any) -> HookJSONOutput:
        """As a turn would end, show them what was said where their words go while they wrote them, if anything was,
        and have them choose what to post: once a turn, so it can't keep them from ending it."""
        if hook_input.get("stop_hook_active"):
            return {}
        draft = str(hook_input.get("last_assistant_message") or "").strip()
        return cast("HookJSONOutput", await self.came_meanwhile(draft))

    async def came_meanwhile(self, draft: str) -> dict[str, Any]:
        """What stops a turn ending, where something was said where their last words `draft` go while they wrote:
        that, who else is writing there, and how to post what they'd written. Nothing, where nothing was."""
        agent = self.store.agent(self.id)
        where = self.hub.posts_to(agent) if agent else None
        if draft in SILENT or where is None:
            return {}
        items = self.deliverable()
        if not any(i.place == where and i.kind in {"message", "edited"} for i in items):
            return {}
        self.draft = draft
        others = await self.hub.writing_there(self.id, where)
        given = f"{await self.take(items)}\n\n{writing_now(others)}{self.where_words_go()}\n\n{MEANWHILE}"
        return {"decision": "block", "reason": given}

    async def wait_inbox(self, who: dict[str, str], within: float | None) -> str:
        """Wait until something that wakes them comes from `who` (keys to the names they were asked for by), or from anyone, and give them all that's waiting."""
        deadline = None if within is None else time.monotonic() + within
        while True:
            items = self.deliverable()
            if any(i.wakes and (not who or i.from_key in who) for i in items):
                return f"{await self.take(items)}\n\n{self.where_words_go()}"
            if self.hub.draining:  # which would keep wick from starting again until it's given up on this turn
                given = f"{await self.take(items)}\n\n" if items else ""
                return (
                    f"{given}Nothing you were waiting for came yet, and hearth's app is about to start again: what "
                    "comes meanwhile wakes you once it's back."
                )
            self.stop_typing()  # they're waiting on someone else's words now
            self.arrived.clear()
            timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
            if timeout == 0:
                waited = f" from {', '.join(sorted(who.values()))}" if who else ""
                return f"Nothing came{waited} in {within / 60:.0f} minutes." if within else "Nothing came."
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.arrived.wait(), timeout=timeout)

    async def finish(self) -> None:
        why = self.ending or "they ended"
        await self.disconnect()
        await self.hub.ended(self.id, why, handed_to=self.handing_to)


def picked(offers: list[dict[str, Any]], name: str, where: Any) -> tuple[dict[str, Any] | None, str]:
    """What's offered as `name`, in the circle `where` names if it's given: or nothing, and why."""
    found = [
        o
        for o in offers
        if o["name"] == name and (where is None or str(where) in {o["circle"]["name"], str(o["circle"]["id"])})
    ]
    if len(found) == 1:
        return found[0], ""
    if found:
        places = ", ".join(sorted(f"`{o['circle']['name']}`" for o in found))
        return None, f'`{name}` is offered in {places}, so it didn\'t start: say which with `"in"` beside it.'
    there = f" in {where}" if where is not None else ""
    return None, (
        f"`{name}` in `~/mcp.json` isn't offered{there} where you see what's made, so it didn't start: "
        "`curl http://localhost:5810/offers` says what is."
    )


async def claude_models(config: Config) -> list[models.Model]:
    """What Claude Code says it has as it begins, in the room `wick check` uses, made fresh, with nobody in it and
    nothing asked of it."""
    await asyncio.to_thread(room.remove, 0)
    script = await asyncio.to_thread(room.prepare, config, 0, "check")
    client = ClaudeSDKClient(
        ClaudeAgentOptions(
            cli_path=str(script),
            cwd=str(room.home_of(config, 0)),
            setting_sources=[],
            strict_mcp_config=True,
            settings=room.claude_settings(),
        )
    )
    try:
        async with asyncio.timeout(120):
            await client.connect()
            return models.of_claude(await client.get_server_info())
    finally:
        with contextlib.suppress(Exception):
            await client.disconnect()
        await asyncio.to_thread(room.stop, 0)
