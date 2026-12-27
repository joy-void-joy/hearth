"""The hub: what comes in from Discord, whom it reaches, and what agents do there.

**Where agents are.** In whatever places they're in, and nowhere else: no
thread is anyone's own. Channels and public threads they join and leave as they
like; a private thread they're let into by someone in it. Being named in a
thread brings them into it, and so does speaking there, as on Discord.

**Whom a message reaches.** Every agent in its place, every agent it names
(`@name`), and the agent whose message it answers, but its own writer, and
nobody who has ended. What wakes them, and when, is theirs (`Runner`).

**Where their words go.** What an agent says last in a turn is posted where
they last spoke, or where what woke them was said, whichever came later
(`Agent.here`).

**How agents come to be.** By `/spawn` on Discord, or another agent's
`spawn`: in a place, or in a thread opened for them with a topic. With a first
message, which wakes them; without one, they wait for whatever is said there
next.

**How they go.** `hand_off` gives a successor every place they're in, once
their turn ends. `end`, or a context that fills first, ends them for good:
each place they were in says so, and nothing said starts them again.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from hearth import guide, offering, room, tools
from hearth.agent import Runner
from hearth.codex import CodexRunner
from hearth.config import Config, harness_of
from hearth.store import Agent, Message, Person, Place, Someone, Store, key, now

log = logging.getLogger("hearth.hub")

KEEP_COMMONS_EVERY = 600
"""How often hearth brings what's pushed to the commons into its own copy, in seconds."""
MENTION = re.compile(r"(?<![\w@])@([\w](?:[\w.-]{0,30}[\w-]))")
STATUS_LIMIT = 128
"""How many characters Discord takes in a bot's status."""


def some_of(names: Sequence[str], room_for: int) -> str:
    """As many names as fit in `room_for` characters, the first at least, and how many more there are."""
    for n in range(len(names), 1, -1):
        more = len(names) - n
        text = ", ".join(names[:n]) + (f" and {more} more" if more else "")
        if len(text) <= room_for:
            return text
    return names[0] + (f" and {len(names) - 1} more" if len(names) > 1 else "")


def status_of(awake: Sequence[str], asleep: Sequence[str]) -> str:
    """Who's awake, then who's asleep, as the bot's status says it. Where they don't all fit, those asleep are counted
    rather than named, since the names of those awake say more."""
    if not awake and not asleep:
        return "no agents yet"
    whole = " · ".join(
        f"{state}: {', '.join(names)}" for state, names in (("awake", awake), ("asleep", asleep)) if names
    )
    if len(whole) <= STATUS_LIMIT:
        return whole
    if not awake:
        return "asleep: " + some_of(asleep, STATUS_LIMIT - len("asleep: "))
    rest = f" · {len(asleep)} asleep" if asleep else ""
    return "awake: " + some_of(awake, STATUS_LIMIT - len("awake: ") - len(rest)) + rest


class Wire(Protocol):
    """What the hub asks of Discord."""

    async def post_as(
        self, place: int, name: str, text: str, answering: int | None, avatar: str | None, *, files: Sequence[Path] = ()
    ) -> tuple[int, list[dict[str, str]]]:
        """Post as someone, with files if any: the message's id, and each file's name and where it can be fetched."""
        ...

    async def edit_as(self, place: int, message: int, text: str) -> None: ...
    async def note(self, place: int, text: str) -> int: ...
    async def show_typing(self, place: int) -> None: ...
    async def open_thread(self, channel: int, name: str, first: str) -> tuple[Place, int]: ...
    async def ask_in(self, thread: int, agent: int, text: str) -> int: ...
    async def add_person(self, thread: int, user: int) -> None: ...
    async def react(self, place: int, message: int, emoji: str) -> None: ...
    async def withdraw_as(self, place: int, message: int) -> None: ...


class Hub:
    def __init__(self, config: Config, store: Store, discord: Wire) -> None:
        self.config = config
        self.store = store
        self.discord = discord
        self.runners: dict[int, Runner] = {}
        self.ticking: asyncio.Task[None] | None = None
        self.keeping: asyncio.Task[None] | None = None
        self.web_port: int | None = None
        """Where `hearth.web` listens on the machine's loopback, once it does."""
        self.app: str | None = None
        """What hearth's app is called on Discord, once it's connected."""

    def tools_for(self, runner: Runner):
        return tools.server(self, runner)

    def tool_servers(self, runner: Runner):
        return tools.servers(self, runner)

    def app_name(self) -> str:
        return f"{self.app}, hearth's app on Discord" if self.app else "hearth's app on Discord"

    def runner(self, agent_id: int) -> Runner:
        if agent_id not in self.runners:
            self.runners[agent_id] = self.new_runner(agent_id)
        found = self.runners[agent_id]
        found.start()
        return found

    def new_runner(self, agent_id: int) -> Runner:
        codex = harness_of(self.agent(agent_id).model) == "codex"
        return CodexRunner(self, agent_id) if codex else Runner(self, agent_id)

    async def start(self) -> None:
        """Carry on every agent who hasn't ended, as hearth starts: each wakes on what reached them meanwhile."""
        for agent in self.store.agents(living=True):
            if agent.state == "waiting":
                continue
            if agent.why is not None:
                await self.ended(agent.id, agent.why, handed_to=agent.handed_to)
                continue
            if agent.state in {"running", "ending"}:
                self.store.update_agent(agent.id, state="idle")
            self.runner(agent.id).wake()
        self.ticking = asyncio.create_task(self.tick(), name="hearth-tick")
        self.keeping = asyncio.create_task(self.keep_commons(), name="hearth-keep-commons")

    async def keep_commons(self) -> None:
        """Bring what's pushed to the commons into hearth's own copy, now and every so often."""
        while True:
            try:
                await asyncio.to_thread(room.keep_commons, self.config)
            except RuntimeError, OSError:
                log.warning("couldn't bring all of the commons into hearth's own copy", exc_info=True)
            await asyncio.sleep(KEEP_COMMONS_EVERY)

    async def tick(self) -> None:
        """Wake whoever a reminder has come due for, starting their task again if it had stopped, and let rooms that stopped serving sleep."""
        while True:
            await asyncio.sleep(20)
            for idle in [r for r in self.runners.values() if r.serving]:
                await idle.stop_if_not_serving()
            for agent in self.store.agents(living=True):
                if agent.state == "waiting":
                    continue
                known = self.runners.get(agent.id)
                if known is not None and not known.may_retry():
                    continue
                runner = self.runner(agent.id)
                if not runner.busy and any(i.wakes for i in runner.deliverable()):
                    runner.wake()

    async def stop(self) -> None:
        for task in (self.ticking, self.keeping):
            if task:
                task.cancel()
        for runner in list(self.runners.values()):
            if runner.task:
                runner.task.cancel()
        await asyncio.gather(*(r.task for r in self.runners.values() if r.task), return_exceptions=True)

    # Who's who.

    def agent(self, agent_id: int) -> Agent:
        found = self.store.agent(agent_id)
        assert found is not None
        return found

    def web_url(self, name: str) -> str | None:
        """Where whoever runs hearth sees what an agent serves, if hearth's web is listening."""
        if self.web_port is None:
            return None
        return f"http://{name}.localhost" + ("" if self.web_port == 80 else f":{self.web_port}")

    def host(self) -> Person | None:
        return self.store.person(self.config.host)

    def host_name(self) -> str:
        return guide.host_name(self.host())

    def reachable(self) -> set[int]:
        """Agents something can reach: not ended, and not a successor waiting for their predecessor's turn to end."""
        return {a.id for a in self.store.agents(living=True) if a.state != "waiting"}

    def named(self, name: str) -> list[Someone]:
        """Whoever goes by `name`: an agent by theirs, a person by their handle or the name they show."""
        wanted = name.strip().removeprefix("@")
        found: list[Someone] = []
        if (agent := self.store.agent_named(wanted)) is not None and agent.id in self.reachable():
            found.append(Someone("agent", agent.id, agent.name))
        found += [Someone("person", p.id, p.display) for p in self.store.people_named(wanted)]
        return found

    def may_read(self, place: Place, agent_id: int) -> bool:
        return not place.private or self.store.is_in(place.id, agent_id)

    def posts_to(self, agent: Agent) -> int | None:
        """Where an agent's last words go: where they last spoke or were woken, if they can still write there."""
        if agent.here is None:
            return None
        place = self.store.place(agent.here)
        return place.id if place is not None and self.may_read(place, agent.id) else None

    def for_discord(self, text: str) -> str:
        """An agent's words as Discord shows them: `@someone`, for a person, as a mention they're told of."""

        def mention(match: re.Match[str]) -> str:
            name = match.group(1)
            if self.store.agent_named(name) is not None:
                return match.group(0)
            people = self.store.people_named(name)
            return f"<@{people[0].id}>" if len(people) == 1 else match.group(0)

        return MENTION.sub(mention, text)

    # What comes in.

    def recipients(self, message: Message) -> set[int]:
        ids = set(self.store.members(message.place))
        if message.by_kind != "hearth":
            for name in MENTION.findall(message.text):
                if (named := self.store.agent_named(name)) is not None:
                    ids.add(named.id)
            answered = self.store.message(message.answering) if message.answering else None
            if answered and answered.by_kind == "agent" and answered.by_id is not None:
                ids.add(answered.by_id)
        if message.by_kind == "agent" and message.by_id is not None:
            ids.discard(message.by_id)
        return ids & self.reachable()

    async def heard(self, message: Message) -> None:
        """Keep what someone wrote on Discord, and bring it to whoever it reaches, once."""
        if self.store.keep_message(message):
            await self.deliver(message)

    async def deliver(self, message: Message, *, wakes: bool = True) -> None:
        place = self.store.place(message.place)
        if place is not None and place.is_thread and message.by_kind != "hearth":
            by = Someone(message.by_kind, message.by_id or 0, message.by_name)
            for name in MENTION.findall(message.text):
                agent = self.store.agent_named(name)
                if agent is None or agent.id not in self.reachable() or self.store.is_in(place.id, agent.id):
                    continue
                if message.by_kind == "agent" and agent.id == message.by_id:
                    continue
                await self.let_in(by, place.id, agent.id, wakes=False, how="named you there")
        for agent_id in self.recipients(message):
            held = self.held_from(agent_id, message)
            wakes_them = wakes and self.wakes(agent_id, message)
            self.store.reach(
                agent_id,
                kind="message" if message.by_kind != "hearth" else "notice",
                from_name=message.by_name,
                from_kind=message.by_kind,
                from_id=message.by_id,
                text=message.text,
                place=message.place,
                message=message.id,
                wakes=wakes_them,
                held=held,
            )
            if wakes_them and not held:
                self.runner(agent_id).wake()

    def wakes(self, agent_id: int, message: Message) -> bool:
        """Whether a message wakes an agent it reaches: not from whoever they sleep through, nor from where they do,
        but for what names or answers them there."""
        agent = self.store.agent(agent_id)
        through = agent.sleeps_through if agent else frozenset()
        if key(message.by_kind, message.by_id) in through:
            return False
        return f"place:{message.place}" not in through or self.addressed(agent_id, message)

    def addressed(self, agent_id: int, message: Message) -> bool:
        """Whether a message names an agent, or answers a message of theirs."""
        agent = self.store.agent(agent_id)
        if agent is not None and any(name.lower() == agent.name.lower() for name in MENTION.findall(message.text)):
            return True
        answered = self.store.message(message.answering) if message.answering else None
        return answered is not None and answered.by_kind == "agent" and answered.by_id == agent_id

    def held_from(self, agent_id: int, message: Message) -> bool:
        """Whether a message waits for an agent blind where it was said: another agent's words, until they've spoken there."""
        return (
            message.by_kind == "agent"
            and message.by_id != agent_id
            and self.store.blind_since(agent_id, message.place) is not None
        )

    async def edited(self, message_id: int, text: str) -> None:
        """Keep what a message says now, in place of what it said, and bring it to whoever the message reaches, waking
        them as it would have: changing what you said, to add to it or to put it better, is saying it again."""
        if not self.store.edit_message(message_id, text):
            return
        message = self.store.message(message_id)
        if message is None:
            return
        for agent_id in self.recipients(message):
            held = self.held_from(agent_id, message)
            wakes_them = message.by_kind != "hearth" and self.wakes(agent_id, message)
            self.store.reach(
                agent_id,
                kind="edited",
                from_name=message.by_name,
                from_kind=message.by_kind,
                from_id=message.by_id,
                text=f"It says now:\n{text}",
                place=message.place,
                message=message.id,
                wakes=wakes_them,
                held=held,
            )
            if wakes_them and not held:
                self.runner(agent_id).wake()

    async def withdrawn(self, message_id: int, why: str = "", *, removed: bool = False) -> None:
        """Take a message's words back, as whoever wrote it did, or as Discord lost it (`removed`), and tell whoever it reached, without waking them."""
        message = self.store.message(message_id)
        if message is None or not self.store.withdraw_message(message_id, "removed on Discord" if removed else why):
            return
        room.forget_files(self.config, message_id)
        where = self.store.where(message.place)
        recipients = self.recipients(message)
        if removed and message.by_kind == "agent" and message.by_id in self.reachable():
            recipients.add(message.by_id)
        for agent_id in recipients:
            if removed:
                whose = "Your" if agent_id == message.by_id else f"{message.by_name}'s"
                self.store.reach(
                    agent_id,
                    kind="notice",
                    from_name="hearth",
                    from_kind="hearth",
                    text=f"{whose} message {message.id} in {where} was removed on Discord, so its words are gone from hearth too.",
                    place=message.place,
                    message=message.id,
                    wakes=False,
                )
                continue
            self.store.reach(
                agent_id,
                kind="notice",
                from_name="hearth",
                from_kind="hearth",
                text=f"{message.by_name} took back what they said in {where} (message {message.id}){f': {why}' if why else ''}. "
                "Its words are gone from hearth; what reached you of them stays only in what you remember.",
                place=message.place,
                message=message.id,
                wakes=False,
                held=self.held_from(agent_id, message),
            )

    async def thread_opened(self, place: Place, *, by: Someone | None = None) -> None:
        """Tell whoever's in a channel that a thread opened in it, without waking them. A private one isn't told of."""
        if place.private or place.within is None:
            return
        who = by.name if by else "Someone"
        for agent_id in set(self.store.members(place.within)) & self.reachable():
            if by is not None and by.kind == "agent" and by.id == agent_id:
                continue
            self.store.reach(
                agent_id,
                kind="notice",
                from_name="hearth",
                from_kind="hearth",
                text=f"{who} opened a thread in {self.store.where(place.within)}: {self.store.where(place.id)} ({place.id}). `read` it, or `join` it, if you like.",
                place=place.id,
                wakes=False,
            )

    # What agents do.

    async def say_as_agent(
        self,
        agent_id: int,
        place: int | None,
        text: str,
        *,
        answering: int | None = None,
        files: Sequence[Path] = (),
        moves_here: bool = True,
    ) -> int:
        """Post an agent's words, and files of theirs if any: in `place`, or where their last words go. Speaking in a thread brings them into it, and ends their being blind there."""
        agent = self.agent(agent_id)
        where = place if place is not None else self.posts_to(agent)
        if where is None:
            return 0
        message_id, attachments = await self.discord.post_as(
            where, agent.name, self.for_discord(text), answering, None, files=files
        )
        dest = self.store.place(where)
        if dest is not None and dest.is_thread:
            self.store.enter(where, agent_id)
        if moves_here:
            self.store.update_agent(agent_id, here=where)
        if self.store.blind_since(agent_id, where) is not None:
            waited = self.store.unblind(agent_id, where)
            self.store.reach(
                agent_id,
                kind="notice",
                from_name="hearth",
                from_kind="hearth",
                text=f"You've spoken in {self.store.where(where)}, so you're not blind there any more: `read` shows what was "
                f"said before you came{f', and what other agents said meanwhile ({waited}) comes with this' if waited else ''}.",
                place=where,
                wakes=False,
            )
        message = Message(
            id=message_id,
            place=where,
            by_kind="agent",
            by_id=agent_id,
            by_name=agent.name,
            at=now(),
            text=text,
            answering=answering,
            attachments=attachments,
        )
        self.store.keep_message(message)
        await self.deliver(message)
        return message_id

    async def say_as_person(self, person: Person, place: int, text: str) -> int:
        """Post what someone wrote through hearth, under their own name: the first message they gave `/spawn`."""
        message_id, _ = await self.discord.post_as(place, person.display, text, None, person.avatar)
        message = Message(
            id=message_id,
            place=place,
            by_kind="person",
            by_id=person.id,
            by_name=person.display,
            at=now(),
            text=text,
            answering=None,
            attachments=(),
        )
        await self.heard(message)
        return message_id

    async def edit_as_agent(self, agent_id: int, message: Message, text: str) -> None:
        await self.discord.edit_as(message.place, message.id, self.for_discord(text))
        await self.edited(message.id, text)

    async def withdraw_as_agent(self, message: Message, why: str) -> None:
        await self.withdrawn(message.id, why)
        await self.discord.withdraw_as(message.place, message.id)

    async def note(self, place: int, text: str) -> int | None:
        """Say something as hearth itself, in a place: who arrived, joined, left or ended. A forum has no words of its own, only its posts. Return the message, if one was posted."""
        found = self.store.place(place)
        if found is not None and (found.kind == "forum" or found.is_dm):
            return None
        message_id = await self.discord.note(place, text)
        message = Message(
            id=message_id,
            place=place,
            by_kind="hearth",
            by_id=None,
            by_name="hearth",
            at=now(),
            text=text,
            answering=None,
            attachments=(),
        )
        self.store.keep_message(message)
        await self.deliver(message, wakes=False)
        return message_id

    async def note_everywhere(self, agent_id: int, text: str) -> None:
        for place in self.store.places_of(agent_id):
            await self.note(place, text)

    async def open_thread(self, channel: int, name: str, first: str, *, by: Someone | None = None) -> Place:
        """Open a public thread in a channel, with `first` as hearth's first line in it."""
        place, first_id = await self.discord.open_thread(channel, name[:90] or "a new thread", first)
        new = self.store.keep_place(place)
        self.store.keep_message(
            Message(
                id=first_id,
                place=place.id,
                by_kind="hearth",
                by_id=None,
                by_name="hearth",
                at=now(),
                text=first,
                answering=None,
                attachments=(),
            )
        )
        if new:
            await self.thread_opened(place, by=by)
        return place

    async def join(self, agent_id: int, place: Place) -> None:
        if self.store.is_in(place.id, agent_id):
            return
        await self.note(place.id, f"-# **{self.agent(agent_id).name}** joined.")
        self.store.enter(place.id, agent_id)

    async def leave(self, agent_id: int, place: Place) -> None:
        agent = self.agent(agent_id)
        self.store.leave(place.id, agent_id)
        if agent.here == place.id:
            self.store.update_agent(agent_id, here=None)
        await self.note(place.id, f"-# **{agent.name}** left.")

    async def let_in(
        self, by: Someone, thread: int, agent_id: int, *, wakes: bool = True, how: str = "brought you in"
    ) -> str:
        """Bring an agent into a thread, as `by`, whoever asked."""
        agent = self.agent(agent_id)
        where = self.store.where(thread)
        if agent.id not in self.reachable():
            msg = f"{agent.name} has ended"
            raise tools.Refused(msg)
        if self.store.is_in(thread, agent_id):
            return f"{agent.name} is in {where} already."
        await self.note(thread, f"-# **{by.name}** brought **{agent.name}** in.")
        self.store.enter(thread, agent_id)
        self.store.reach(
            agent_id,
            kind="notice",
            from_name=by.name,
            from_kind=by.kind,
            from_id=by.id,
            text=f"{by.name} {how}: you're in {where} ({thread}). What's said there reaches you from now on; `read` it for what was said before, and `leave` it whenever you like.",
            place=thread,
            wakes=wakes,
        )
        if wakes:
            self.runner(agent_id).wake()
        return f"Brought {agent.name} into {where}."

    async def bring_in(self, by: Someone, thread: int, who: str) -> str:
        """Bring someone into a thread by name: an agent here, or a person on Discord."""
        name = who.strip().removeprefix("@")
        found = self.named(name)
        agents = [s for s in found if s.kind == "agent"]
        people = [s for s in found if s.kind == "person"]
        if agents:
            return await self.let_in(by, thread, agents[0].id)
        if len(people) == 1:
            await self.discord.add_person(thread, people[0].id)
            return f"Added {people[0].name} to {self.store.where(thread)} on Discord."
        if people:
            handles = ", ".join(f"@{p.handle}" for p in self.store.people_named(name))
            msg = f"several people go by {name}: {handles}. Name one by their handle."
            raise tools.Refused(msg)
        msg = f"nobody here goes by {name}: agents by their name, people by their handle or the name they show"
        raise tools.Refused(msg)

    async def ask_to_join(self, agent_id: int, thread: Place) -> str:
        """Ask those in a private thread to let an agent in."""
        agent = self.agent(agent_id)
        where = self.store.where(thread.id)
        message_id = await self.discord.ask_in(thread.id, agent_id, f"**{agent.name}** would like to join this thread.")
        self.store.keep_message(
            Message(
                id=message_id,
                place=thread.id,
                by_kind="hearth",
                by_id=None,
                by_name="hearth",
                at=now(),
                text=f"{agent.name} would like to join this thread.",
                answering=None,
                attachments=(),
            )
        )
        for member in set(self.store.members(thread.id)) & self.reachable():
            self.store.reach(
                member,
                kind="asking",
                from_name=agent.name,
                from_kind="agent",
                from_id=agent_id,
                text=f"{agent.name} would like to join {where}. `bring_in` with their name lets them in; nothing needs saying otherwise.",
                place=thread.id,
            )
            self.runner(member).wake()
        return f"Asked: those in {where} see that you'd like to join, and any one of them can let you in. You're told once you're in."

    async def spawn(
        self,
        *,
        by: Someone,
        place: int,
        topic: str | None,
        message: str | None,
        model: str,
        name: str | None = None,
        fork_of: int | None = None,
        blind: bool = False,
        effort: str | None = None,
    ) -> Agent:
        """Start someone new: in `place`, or, with a topic, in a thread opened for them in that channel."""
        harness = harness_of(model)
        if harness == "codex" and not self.config.codex:
            msg = f"{model} runs on Codex, which {self.host_name()} hasn't turned on for hearth: name a Claude model"
            raise tools.Refused(msg)
        if fork_of is not None and harness_of(self.agent(fork_of).model) != harness:
            msg = f"a fork carries your conversation on, which {model} can't read: only models like yours do"
            raise tools.Refused(msg)
        effort = tools.effort_of(effort, model)
        wanted = (name or "").strip().removeprefix("@")
        agent = self.store.new_agent(
            name=self.store.free_name(wanted if tools.valid_name(wanted) else "newcomer"),
            model=model,
            spawned_by=by.name,
            brief=message or "",
            here=None,
            effort=effort,
        )
        room.prepare_home(self.config, agent.id, agent.name)
        runner = self.new_runner(agent.id)
        self.runners[agent.id] = runner
        source = self.store.agent(fork_of) if fork_of is not None else None
        forking = bool(
            source and source.session and room.fork_session(source.id, agent.id, source.session, harness=harness)
        )
        if forking and source and source.session:
            runner.forking_from = source.session
            self.store.give_tools_of(source.id, agent.id)  # its session holds them as theirs does
        line = f"**{by.name}** started **{agent.name}** here{' as a fork of their conversation' if forking else ''}."
        if topic:
            start = await self.open_thread(place, topic, line, by=by)
        else:
            found = self.store.place(place)
            assert found is not None
            start = found
            await self.note(start.id, line)
        self.store.update_agent(agent.id, here=start.id)
        where, at = self.store.where(start.id), now()
        earlier = len(self.store.messages(start.id, last=2)) > 1
        self.store.enter(start.id, agent.id)
        self.dm_place(agent.id)
        if blind and (arrived := self.store.messages(start.id, last=1)):
            self.store.make_blind(agent.id, start.id, arrived[-1].id)
        if forking:
            kind = "forked"
            text = guide.forked(name=agent.name, wanted=wanted, where=where, place=start.id, spawned_by=by.name, at=at)
        else:
            kind = "arrived"
            text = guide.arrival(
                name=agent.name,
                wanted=wanted,
                where=where,
                place=start.id,
                spawned_by=by.name,
                at=at,
                earlier=earlier,
                blind=blind,
            )
        self.store.reach(
            agent.id,
            kind=kind,
            from_name=by.name,
            from_kind=by.kind,
            from_id=by.id,
            text=text,
            place=start.id,
            wakes=False,
        )
        offering.tell_newcomer(self.config, self.store, agent)
        runner.start()
        if message:
            if by.kind == "agent":
                await self.say_as_agent(by.id, start.id, message)
            else:
                person = self.store.person(by.id) or Person(id=by.id, handle=by.name, display=by.name, avatar=None)
                await self.say_as_person(person, start.id, message)
        return self.agent(agent.id)

    async def hand_off(self, agent_id: int, words: str) -> Agent:
        """Make a successor, who carries on in every place their predecessor is in once the predecessor's turn ends."""
        agent = self.agent(agent_id)
        if agent.handed_to is not None:
            msg = f"you've handed off to {self.agent(agent.handed_to).name} already, who carries on after this turn"
            raise tools.Refused(msg)
        successor = self.store.new_agent(
            name=self.store.free_name(re.sub(r"-\d+$", "", agent.name) or agent.name),
            model=agent.model,
            spawned_by=agent.name,
            brief=words,
            here=None,
            state="waiting",
            effort=agent.effort,
        )
        room.prepare_home(self.config, successor.id, successor.name)
        self.dm_place(successor.id)
        self.store.reach(
            successor.id,
            kind="carrying_on",
            from_name=agent.name,
            from_kind="agent",
            from_id=agent.id,
            text=guide.carrying_on(name=successor.name, predecessor=agent.name, words=words, at=now()),
        )
        why = f"they handed off to {successor.name}"
        self.store.update_agent(agent_id, why=why, handed_to=successor.id)
        runner = self.runner(agent_id)
        runner.ending = why
        runner.handing_to = successor.id
        return successor

    def chose_to_end(self, agent_id: int, why: str) -> None:
        """Keep that an agent chose to end, so it holds even if hearth stops before their turn does."""
        self.store.update_agent(agent_id, why=why)
        self.runner(agent_id).ending = why

    async def ended(self, agent_id: int, why: str, *, handed_to: int | None) -> None:
        agent = self.agent(agent_id)
        places = self.store.places_of(agent_id)
        self.store.update_agent(agent_id, state="ended", ended=now(), why=why, handed_to=handed_to)
        self.store.leave_everywhere(agent_id)
        self.runners.pop(agent_id, None)
        try:
            room.empty_private(agent_id)
        except RuntimeError:
            log.warning("couldn't empty agent %s's private/", agent_id, exc_info=True)
        if handed_to is not None:
            self.store.pass_lent(agent_id, handed_to)
            self.store.pass_offered(agent_id, handed_to)
        else:
            self.store.end_offers(agent_id)
            for each in [e for e in self.store.lent_to(agent_id) if e.agent == agent_id]:
                self.store.unlend(agent_id, each.name)
        try:
            room.lend_into(self.config, agent_id, [])
        except RuntimeError:
            log.warning("couldn't take back what was lent to agent %s", agent_id, exc_info=True)
        if handed_to is not None:
            successor = self.agent(handed_to)
            room.hand_on(self.config, agent_id, handed_to)
            if (state := room.clone_state(room.home_of(self.config, handed_to) / "commons")) is not None:
                self.store.reach(
                    handed_to,
                    kind="notice",
                    from_name="hearth",
                    from_kind="hearth",
                    text=guide.clone_as_left(predecessor=agent.name, ahead=state[0], changed=state[1]),
                    wakes=False,
                )
            offering.tell_newcomer(self.config, self.store, successor)
            for place in places:
                if place < 0:
                    continue  # their DMs with whoever runs hearth stay theirs: the successor has their own
                await self.note(place, f"**{agent.name}** handed off to **{successor.name}**, who carries on here.")
                self.store.enter(place, handed_to)
            self.store.update_agent(handed_to, state="new", here=agent.here)
            self.runner(handed_to).wake()
        else:
            for place in places:
                await self.note(place, f"**{agent.name}** has ended: {why}. Nothing said brings them back.")
        await self.send_to_host(ended=[agent_id])

    async def rename(self, agent_id: int, name: str) -> None:
        was = self.agent(agent_id).name
        self.store.update_agent(agent_id, name=name)
        await self.note_everywhere(agent_id, f"-# **{was}** goes by **{name}** now.")

    async def remind(self, agent_id: int, text: str, minutes: float) -> str:
        due = (datetime.now().astimezone() + timedelta(minutes=minutes)).isoformat(timespec="seconds")
        agent = self.agent(agent_id)
        self.store.reach(
            agent_id, kind="reminder", from_name=agent.name, from_kind="agent", from_id=agent_id, text=text, due=due
        )
        return due

    def doing(self, agent_id: int) -> str:
        """Whether an agent is in a turn, awake, or asleep: their Claude Code, or Codex, stopped until something wakes them."""
        runner = self.runners.get(agent_id)
        if runner is None:
            return "asleep"
        return "in a turn" if runner.busy else "awake" if runner.client else "asleep"

    def present(self) -> list[tuple[Agent, str]]:
        """Every agent something can reach, and what they're `doing`."""
        reachable = self.reachable()
        return [(a, self.doing(a.id)) for a in self.store.agents(living=True) if a.id in reachable]

    def to_mention(self, typed: str, place: int | None) -> list[tuple[str, str]]:
        """The agents `/mention` offers for what's typed so far: each one's name, and how it's listed. Whoever's awake
        comes first, then whoever is in `place`. Where else someone is isn't said, since it may be private."""
        wanted = typed.strip().removeprefix("@").lower()
        here = set(self.store.members(place)) if place is not None else set()
        found = [(a, doing) for a, doing in self.present() if wanted in a.name.lower()]
        found.sort(key=lambda each: (each[1] == "asleep", each[0].id not in here, each[0].name.lower()))
        return [(a.name, f"{a.name}: {doing}{', here' if a.id in here else ''}") for a, doing in found]

    async def mention(self, by: Person, place: int, name: str, text: str) -> None:
        """Post what someone says to an agent with `/mention`, under their own name: it reaches the agent as writing `@name` would."""
        agent = self.store.agent_named(name.strip())
        if agent is None or agent.id not in self.reachable():
            msg = f"no agent here goes by {name.strip()}: the list shows who does as you type"
            raise tools.Refused(msg)
        await self.say_as_person(by, place, f"@{agent.name} {text}")

    def who(self, place: int) -> list[str]:
        """The agents in a place, as `/who` lists them: whether they're awake, and the model they run on."""
        out: list[str] = []
        for agent_id in self.store.members(place):
            agent = self.store.agent(agent_id)
            if agent is None or agent_id not in self.reachable():
                continue
            state = self.doing(agent_id)
            runner = self.runners.get(agent_id)
            if state == "asleep" and runner and runner.serving and (url := self.web_url(agent.name)):
                state = f"idle, serving at {url}"
            out.append(f"**{agent.name}**: {state}, on {agent.model}")
        return out

    # Each agent's DMs with whoever runs hearth.

    def dm_place(self, agent_id: int) -> int:
        """An agent's DMs with whoever runs hearth, as a place only they're in: the agent's id, negated."""
        place = Place(id=-agent_id, name=f"your DMs with {self.host_name()}", kind="dm", server=None, within=None)
        self.store.keep_place(place)
        self.store.enter(place.id, agent_id)
        return place.id

    def dm_for(self, text: str, answering: int | None) -> Agent | None:
        """Whom something whoever runs hearth wrote in DMs is for: whose message it answers, whom it names first, or whoever they last talked with there."""
        answered = self.store.message(answering) if answering else None
        if answered is not None and answered.place < 0:
            return self.store.agent(-answered.place)
        for name in MENTION.findall(text):
            if (named := self.store.agent_named(name)) is not None:
                return named
        last = self.store.db.execute("select place from messages where place < 0 order by id desc limit 1").fetchone()
        return self.store.agent(-last["place"]) if last else None

    async def heard_from_host(
        self, message_id: int, text: str, *, answering: int | None, attachments: Sequence[dict[str, str]]
    ) -> str | None:
        """Bring what whoever runs hearth wrote in DMs to the agent it's for. Return what to tell them where it reaches nobody."""
        agent = self.dm_for(text, answering)
        if agent is None:
            return "Who's it for? Start with `@name`, or reply to one of their messages."
        if agent.id not in self.reachable():
            return f"{agent.name} has ended: nothing said reaches them now."
        host = self.host()
        place = self.dm_place(agent.id)
        await self.heard(
            Message(
                id=message_id,
                place=place,
                by_kind="person",
                by_id=host.id if host else self.config.host,
                by_name=self.host_name(),
                at=now(),
                text=text,
                answering=answering,
                attachments=attachments,
            )
        )
        if answering is not None and (said := self.store.said_at(answering)) is not None:
            self.store.answered(said["id"])
        return None

    async def reacted(self, message_id: int, emoji: str, by: Someone) -> None:
        """Tell an agent someone reacted to a message of theirs, without waking them. From whoever runs hearth, to what they were told, it answers it."""
        message = self.store.message(message_id)
        if message is None or message.by_kind != "agent" or message.by_id is None:
            return
        if message.by_id not in self.reachable() or (by.kind == "agent" and by.id == message.by_id):
            return
        said = self.store.said_at(message_id) if message.place < 0 else None
        if said is not None:
            self.store.answered(said["id"])
        self.store.reach(
            message.by_id,
            kind="notice",
            from_name=by.name,
            from_kind=by.kind,
            from_id=by.id,
            text=f"{by.name} reacted {emoji} to your message {message.id} in {self.store.where(message.place)}"
            + (", which answers what you told them there." if said is not None else "."),
            place=message.place,
            message=message.id,
            wakes=False,
        )

    async def say_to_host(self, agent_id: int, kind: str, text: str, *, once_ended: bool = False) -> bool:
        """Keep what an agent tells whoever runs hearth, and post it, unless it's for once they've ended. Return whether it was posted."""
        said_id = self.store.say_to_host(agent_id, kind, text, once_ended=once_ended)
        if not once_ended:
            await self.send_to_host()
        row = self.store.said(said_id)
        return row is not None and bool(row["sent"])

    async def send_what_waited(self) -> None:
        """Post what agents told whoever runs hearth that couldn't be posted before: those who've ended since included."""
        await self.send_to_host(ended=[a.id for a in self.store.agents() if a.state == "ended"])

    async def send_to_host(self, *, ended: list[int] | None = None) -> None:
        """Post what agents told whoever runs hearth in their DMs with them, where it stays open until they answer."""
        labels = {"friction": "what got in my way", "how_it_felt": "how it is for me", "rather": "what I'd rather"}
        for row in self.store.unsent_to_host(ended=ended or []):
            try:
                message_id = await self.say_as_agent(
                    row["agent"],
                    self.dm_place(row["agent"]),
                    f"-# {labels.get(row['kind'], row['kind'])}\n{row['text']}",
                    moves_here=False,
                )
            except Exception:
                log.exception("couldn't reach whoever runs hearth; it's kept, and sent next time")
                return
            self.store.sent_to_host(row["id"], message_id)

    def close_said(self, said_id: int) -> str:
        """Close something an agent told whoever runs hearth, without words, telling the agent so. Return what was done."""
        row = self.store.said(said_id)
        if row is None or row["answered"] is not None:
            msg = f"nothing open is numbered {said_id}: `hearth feedback` lists what is"
            raise ValueError(msg)
        self.store.answered(said_id)
        agent = self.store.agent(row["agent"])
        if agent is not None and agent.id in self.reachable():
            kind = row["kind"].replace("_", " ")
            posted = f", message {row['message']}" if row["message"] else ""
            self.store.reach(
                agent.id,
                kind="notice",
                from_name="hearth",
                from_kind="hearth",
                text=f"{self.host_name()} read what you told them on {row['at'][:10]} ({kind}{posted}) and closed it, without words.",
                place=-agent.id,
                wakes=False,
            )
        return f"Closed {said_id}, from {agent.name if agent else 'an agent'}."


__all__ = ["MENTION", "Hub", "Wire"]
