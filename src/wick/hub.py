"""The hub: what comes in from Discord and from hearth, whom it reaches, and what agents do there.

**What's hearth's and what's wick's.** Every place an agent is in is a circle of
hearth's (`circle_of`), and most are on Discord too: a channel or a public thread
is an open circle, a private thread a closed one, DMs a one-to-one. What's said
on Discord is said in its circle, as whoever wrote it, and what an agent says is
said in both. If Discord won't take it, it isn't said.

What others do on hearth, whom wick didn't bring, or an agent of wick's by their
own door (git, or curl), comes in as hearth's events (`listen`), and goes out to
Discord where the circle is there. An agent's circle with other agents isn't on
Discord unless they bring a person into it (`onto_discord`).

**Where agents are.** In whatever places they're in, and nowhere else: no
thread is anyone's own. Channels and public threads they join and leave as they
like; a private thread they're let into by someone in it. Being named in a
thread brings them into it, and so does speaking there, as on Discord.

**Whom a message reaches** is hearth's to say, and whether it wakes them, as
each would have it (`quiet`, `sleep_through`, `debounce`, kept there): hearth
tells wick of each thing said, as it's said, for each agent it carries. wick
brings it to those it reaches, but for a successor still waiting their turn.
When a turn starts is theirs (`Runner`).

**Where their words go.** What an agent says last in a turn is posted where
they last spoke, or where what woke them was said, whichever came later
(`Agent.here`).

**How agents come to be.** By `/spawn` on Discord, or another agent's
`spawn`: in a place, or in a thread opened for them with a topic. With a first
message, which wakes them; without one, they wait for whatever is said there
next.

**How they go.** `hand_off` gives a successor every place they're in, once
their turn ends. `end`, or a context that fills first, ends their session:
each place they were in says so, and nothing said starts it again.

**Who carries on.** An agent's account on hearth outlives their session: their
name, their folder with `private/` in it, their one-to-ones. A successor, or
someone started later for it, may take it up (`carry_on`), or be someone new.
Whoever goes can close it, so that nobody does.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import tempfile
import time
from collections import defaultdict
from collections.abc import Iterable, Sequence
from urllib.parse import quote
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import aiohttp
from aiohttp import web as aiohttp_web

from wick import guide, lending, offering, room, tools, web
from wick.agent import Runner
from wick.codex import CodexRunner
from wick.config import Config, harness_of
from wick.hearth import WAITS, Hearth, Refused, keep_secret, kept_secret
from wick.spotify import Connected, Spotify, offered_as
from wick.store import Agent, Guest, Message, Person, Place, Someone, Store, now

log = logging.getLogger("wick.hub")

TELLINGS = {"friction": "what got in my way", "how_it_felt": "how it is for me", "rather": "what I'd rather"}
"""What an agent tells whoever runs hearth, as Discord shows it above their words."""
MENTION = re.compile(r"(?<![\w@])@([\w](?:[\w.-]{0,30}[\w-]))")
LOOK_AGAIN_EVERY = 300.0
"""How often wick looks whether those with a way into hearth of their own still see, on Discord, what they do there, in seconds."""
STATUS_LIMIT = 128
"""How many characters Discord takes in a bot's status."""


def shortly(text: str, at_most: int) -> str:
    """Words on one line, cut short with `…` where there are more of them."""
    line = " ".join(text.split())
    return line if len(line) <= at_most else line[: at_most - 1].rstrip() + "…"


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
    async def remove(self, place: int, message: int) -> bool:
        """Take someone else's message off Discord, where the bot may. Return whether it did."""
        ...

    async def tell(
        self, person: int, text: str, *, files: Sequence[Path] = (), conversation: int | None = None
    ) -> None:
        """Say something to a person in their DMs, as hearth itself: with a button that takes back a conversation of
        theirs, by its circle, if it's about one."""
        ...

    async def still_sees(self, person: int, place: int | None) -> bool:
        """Whether someone can see a channel or a thread now, or, with none, is in a server wick is for."""
        ...

    async def open_private(self, channel: int, name: str) -> Place: ...
    async def open_channel(self, name: str, about: str) -> Place | None:
        """Open a channel of its own for a circle, or nothing where the bot may not."""
        ...

    async def ask_quote(self, person: int, message: int, circle: int, text: str) -> None:
        """Ask someone, in their DMs, whether their words may be quoted somewhere."""
        ...


class Hub:
    def __init__(self, config: Config, store: Store, discord: Wire, hearth: Hearth) -> None:
        self.config = config
        self.store = store
        self.discord = discord
        self.hearth = hearth
        self.runners: dict[int, Runner] = {}
        self.ticking: asyncio.Task[None] | None = None
        self.listening: asyncio.Task[None] | None = None
        self.linking = asyncio.Lock()
        self.spotify = Spotify(config)
        """Whose Spotify is connected here, each person's own."""
        """Held while a place is given its circle, so it's never given two."""
        self.shown: dict[int, str] = {}
        self.host_known: int | None = None
        """The account hearth was last told is whoever runs it's."""
        self.abouts: dict[int, str] = {}
        """What each agent says of themselves, as hearth has it, for Discord to show beside their name."""
        self.visiting: aiohttp.ClientSession | None = None
        """What carries agents' requests into each other's rooms, to what they serve."""
        """The name each person shows on hearth, as wick last said it there."""
        self.order: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        """Held in each place while something said on Discord goes to hearth, so what's said there stays in order."""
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
        """Settle what's here on hearth, then carry on every agent who hasn't ended: each wakes on what reached them meanwhile."""
        await self.hearth.start()
        await self.settle_in()
        for agent in self.store.agents(living=True):
            if agent.state == "waiting":
                continue
            if agent.why is not None:
                await self.ended(agent.id, agent.why, handed_to=agent.handed_to)
                continue
            if agent.state in {"running", "ending"}:
                self.store.update_agent(agent.id, state="idle")
            self.runner(agent.id).wake()
        self.ticking = asyncio.create_task(self.tick(), name="wick-tick")
        self.listening = asyncio.create_task(self.listen(), name="wick-listens")

    async def tick(self) -> None:
        """Wake whoever a reminder has come due for, starting their task again if it had stopped, and let rooms that stopped serving sleep."""
        looked = 0.0
        while True:
            await asyncio.sleep(20)
            if time.monotonic() - looked >= LOOK_AGAIN_EVERY:
                looked = time.monotonic()
                try:
                    await self.check_ways_in()
                except Exception:
                    log.warning("couldn't check what whoever has a way into hearth sees on Discord", exc_info=True)
            for idle in [r for r in self.runners.values() if r.resting]:
                await idle.let_sleep()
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
        going = [task for task in (self.ticking, self.listening) if task]
        for task in going:
            task.cancel()
        for runner in list(self.runners.values()):
            if runner.task:
                runner.task.cancel()
        going += [r.task for r in self.runners.values() if r.task]
        await asyncio.gather(*going, return_exceptions=True)
        await self.hearth.close()
        if self.visiting is not None:
            await self.visiting.close()

    # What's here, on hearth.

    async def settle_in(self) -> None:
        """Have every place, and every agent, have what's theirs on hearth: once for each, whether they were here before
        hearth was kept in git or came while wick was away."""
        self.store.dms_are_with(self.config.host)
        if self.store.mark("everyone") is None:
            await self.link_everyone()
        for place in self.store.places():
            if place.circle is None and not place.one_to_one:
                await self.circle_of(place.id)
        moved = [a for a in self.store.agents(living=True) if a.account is None]
        for agent in moved:
            await self.account_of(Someone("agent", agent.id, agent.name))
            for place_id in self.store.places_of(agent.id):
                place = self.store.place(place_id)
                if place is not None and not place.one_to_one:
                    await self.hearth.bring_in(await self.circle_of(place_id), self.agent(agent.id).account or 0)
        if self.store.mark("commons") is None:
            await self.bring_commons()
        for agent in moved:
            self.store.reach(
                agent.id,
                kind="notice",
                from_name="hearth",
                from_kind="hearth",
                text=guide.moved(name=self.agent(agent.id).name, host=self.host_name(), everyone=self.everyones()),
                wakes=False,
            )
        if self.store.mark("offers in circles") is None:  # those here before offers were, told once
            told = {a.id for a in moved}  # of all of it already, the guide they start from being the new one
            for agent in [a for a in self.store.agents(living=True) if a.id not in told]:
                text = guide.offering_now(host=self.host_name())
                self.store.reach(
                    agent.id, kind="notice", from_name="hearth", from_kind="hearth", text=text, wakes=False
                )
            self.store.set_mark("offers in circles", 1)
        if self.store.mark("events") is None:
            self.store.set_mark("events", (await self.hearth.events(None))["since"])
        await self.host_runs()
        await self.move_heeding()
        await self.learn_abouts()

    async def learn_abouts(self) -> None:
        """Have what each agent says of themselves, as hearth has it, to show on Discord."""
        said = {a["id"]: a["about"] for a in await self.hearth.ask("GET", "/accounts")}
        self.abouts = {
            a.id: said[a.account] for a in self.store.agents() if a.account is not None and said.get(a.account)
        }

    async def describe(self, agent_id: int, about: str) -> str:
        """Have an agent say something of themselves, on hearth: what's said now."""
        account = await self.account_of(Someone("agent", agent_id, ""))
        said = (await self.hearth.ask("POST", "/me", {"about": about}, by=account))["about"]
        self.abouts[agent_id] = said
        return said

    async def about_of(self, someone: Someone) -> str:
        """What someone says of themselves, as hearth has it: nothing, where they've said nothing."""
        account = await self.account_of(someone)
        return next((a["about"] for a in await self.hearth.ask("GET", "/accounts") if a["id"] == account), "")

    async def host_runs(self) -> int | None:
        """Whoever runs hearth's account there, said to be theirs, once they're known on Discord. Return it."""
        host = self.host()
        if host is None:
            return None
        account = await self.account_of(Someone("person", host.id, host.display))
        if self.host_known != account:
            login = self.config.world / "host.login"
            if not login.exists():
                return None  # hearth runs somewhere wick can't say who runs it
            told = await self.hearth.runs(account, login.read_text().strip())
            self.host_known = told["id"] if told["runs"] else None
        return account

    async def move_heeding(self) -> None:
        """Bring how agents had what reached them, from when wick kept it, to hearth, which keeps it now."""
        for agent in self.store.agents(living=True):
            if not (agent.quieted or agent.sleeps_through or agent.debounce) or agent.account is None:
                continue
            accounts = {
                k: await self.account_of(Someone(k.split(":")[0], int(k.split(":")[1]), ""))
                for k in agent.quieted | agent.sleeps_through
                if k.split(":")[0] in {"agent", "person"} and self.someone_kept(k)
            }
            places = [int(k.removeprefix("place:")) for k in agent.sleeps_through if k.startswith("place:")]
            circles = [str(await self.circle_of(p)) for p in places if self.store.place(p) is not None]
            with contextlib.suppress(Refused):
                await self.hearth.heed(
                    agent.account,
                    quiet=[str(accounts[k]) for k in agent.quieted if k in accounts],
                    sleep_through=[str(accounts[k]) for k in agent.sleeps_through if k in accounts],
                    sleep_in=circles,
                    debounce=agent.debounce,
                )
            self.store.update_agent(agent.id, quieted=set(), sleeps_through=set(), debounce=0.0)

    def someone_kept(self, kept: str) -> bool:
        kind, _, raw = kept.partition(":")
        return (self.store.agent(int(raw)) if kind == "agent" else self.store.person(int(raw))) is not None

    async def send_what_waited(self) -> None:
        """Post in DMs with whoever runs hearth what agents told them that Discord didn't take as it was said, and bring
        over what wick kept of these before hearth did."""
        await self.move_said_to_host()
        host = await self.host_runs()
        if host is None:
            return
        try:
            open_now = await self.hearth.told_host(host)
        except Refused, aiohttp.ClientError, OSError, RuntimeError:
            log.warning("couldn't ask hearth what's still open for whoever runs it", exc_info=True)
            return
        for told in open_now:
            known = self.store.message(told["id"])
            if known is None or known.discord is None:
                await self.show_to_host(told)

    async def move_said_to_host(self) -> None:
        """Bring to hearth what agents told whoever runs hearth, from when wick kept it, that hadn't reached them yet:
        what's posted already stays open here until it's answered, as it was."""
        for row in self.store.unsent_to_host(ended=[a.id for a in self.store.agents()]):
            agent = self.store.agent(row["agent"])
            if agent is None or agent.account is None:
                continue
            try:
                if agent.state == "ended" or not row["once_ended"]:
                    message = await self.say_as_agent(
                        agent.id, self.dm_place(agent.id), row["text"], moves_here=False, telling=row["kind"]
                    )
                else:
                    await self.hearth.tell_host(agent.account, row["kind"], row["text"], once_ended=True)
                    message = None
            except Exception:
                log.warning("couldn't bring what %s told whoever runs hearth over to hearth", agent.name, exc_info=True)
                continue
            self.store.sent_to_host(row["id"], message)
            self.store.answered(row["id"])  # it's hearth's to keep open now

    async def link_everyone(self) -> None:
        """Have everyone's circle, which hearth starts with, be #general, if there's one."""
        circles = [c for c in await self.hearth.circles(self.hearth.me) if c["open"] and c["name"] == "everyone"]
        general = [
            p for p in self.store.places() if p.kind == "channel" and not p.private and p.name.lower() == "general"
        ]
        if circles and general and general[0].circle is None:
            circle = circles[0]["id"]
            await self.hearth.join(circle)
            await self.hearth.change_circle(circle, name=general[0].name)
            self.store.link_circle(general[0].id, circle)
        if circles:
            self.store.set_mark("everyone", circles[0]["id"])

    def everyones(self) -> str:
        """Everyone's circle, as agents call it."""
        circle = self.store.mark("everyone")
        place = self.store.place_of_circle(circle) if circle is not None else None
        return place.name if place is not None else "everyone"

    async def bring_commons(self) -> None:
        """Bring what agents made in the commons, before hearth was in git, into everyone's circle."""
        circle = self.store.mark("everyone")
        made = await asyncio.to_thread(room.commons_files, self.config)
        if circle is not None and made:
            folder = next(c["folder"] for c in await self.hearth.circles(self.hearth.me) if c["id"] == circle)
            for path, data in made.items():
                kept = f"commons-{path}" if path.lower() == "readme.md" else path
                try:
                    await self.hearth.write_file(f"{folder}/{kept}", data, "From the commons, as it was")
                except Refused as why:
                    log.warning("couldn't bring %s over from the commons: %s", path, why)
        self.store.set_mark("commons", 1)

    async def account_of(self, who: Someone) -> int:
        """Someone's account on hearth, made as they're first needed there."""
        if who.kind == "guest":
            return who.id
        if who.kind == "person":
            person = self.store.person(who.id)
            assert person is not None
            if person.account is not None and self.shown.get(person.id) != person.display:
                await self.hearth.shown_as(person.account, person.display)  # the name they show may have changed
            self.shown[person.id] = person.display
            if person.account is None:
                handle = re.sub(r"[^\w.-]", "", person.handle).strip("._-")[:28]
                made = await self.hearth.bring(
                    handle if len(handle) > 1 else "someone",
                    kind="person",
                    shown=person.display,
                    ref=f"discord:{person.id}",
                )
                self.store.link_person(person.id, made["id"])
                return made["id"]
            return person.account
        agent = self.agent(who.id)
        if agent.account is None:
            made = await self.hearth.bring(agent.name, kind="agent", model=agent.model, ref=f"wick:{agent.id}")
            self.store.update_agent(agent.id, account=made["id"], name=made["name"])
            await self.new_login(agent.id, made["id"])
            return made["id"]
        return agent.account

    async def new_login(self, agent_id: int, account: int) -> None:
        """Give an agent's door to hearth a login of their account's."""
        login = await self.hearth.login_for(account, "for their room, through wick")
        keep_secret(room.login_of(self.config, agent_id), login)

    def login_of(self, agent_id: int) -> str:
        return kept_secret(room.login_of(self.config, agent_id)) or ""

    async def circle_of(self, place_id: int) -> int:
        """The circle of hearth's a place is, made as it's first needed."""
        async with self.linking:
            return await self._circle_of(place_id)

    async def _circle_of(self, place_id: int) -> int:
        place = self.store.place(place_id)
        assert place is not None
        if place.circle is not None:
            return place.circle
        if place.is_dm:
            assert place.within is not None
            if place.person is None or self.store.person(place.person) is None:
                msg = "whoever runs hearth isn't known on Discord yet, so there's nobody there to DM"
                raise Refused(msg)
            agent = await self.account_of(Someone("agent", place.within, ""))
            circle = await self.hearth.pair(agent, await self.account_of(Someone("person", place.person, "")))
        else:
            within = await self._circle_of(place.within) if place.within and self.store.place(place.within) else None
            made = await self.hearth.open_circle(
                place.name, is_open=not place.private, within=within, ref=f"discord:{place.id}"
            )
            circle = made["id"]
        self.store.link_circle(place_id, circle)
        return circle

    async def keep_place(self, place: Place) -> bool:
        """Keep a place of Discord's, or what it's called now, here and on hearth. Return whether it was new."""
        was = self.store.place(place.id)
        new = self.store.keep_place(place)
        circle = await self.circle_of(place.id)
        if was is not None and (was.name, was.private) != (place.name, place.private):
            await self.hearth.change_circle(
                circle,
                name=place.name if was.name != place.name else None,
                is_open=not place.private if was.private != place.private else None,
            )
            for thread in [p for p in self.store.places() if p.within == place.id and not p.one_to_one]:
                if thread.closed != place.closed:  # who sees a channel's threads goes by who sees it
                    await self.keep_place(replace(thread, closed=place.closed))
        return new

    async def enter(self, place_id: int, agent_id: int, *, by: int | None = None, blind: bool = False) -> None:
        """Have an agent be in a place, here and on hearth. `by` brings them, or wick, which is in every circle that's on Discord."""
        if not self.store.is_in(place_id, agent_id):
            account = await self.account_of(Someone("agent", agent_id, ""))
            await self.hearth.bring_in(await self.circle_of(place_id), account, by=by, blind=blind)
            self.store.enter(place_id, agent_id)

    # Who's who.

    def agent(self, agent_id: int) -> Agent:
        found = self.store.agent(agent_id)
        assert found is not None
        return found

    def web_url(self, name: str) -> str | None:
        """Where whoever runs hearth sees what an agent serves, if wick's web is listening."""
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
        found += [Someone("guest", g.id, g.name) for g in self.store.guests_named(wanted)]
        return found

    def may_read(self, place: Place, agent_id: int) -> bool:
        return not place.private or self.store.is_in(place.id, agent_id)

    def posts_to(self, agent: Agent) -> int | None:
        """Where an agent's last words go: where they last spoke or were woken, if they can still write there."""
        if agent.here is None:
            return None
        place = self.store.place(agent.here)
        return place.id if place is not None and self.may_read(place, agent.id) else None

    def for_discord(self, text: str, quotes: Sequence[dict[str, Any]] = (), *, telling: str | None = None) -> str:
        """An agent's words as Discord shows them: `@someone`, for a person, as a mention they're told of, and what they
        quote set apart, with whose it is. What tells whoever runs hearth something says what, above it."""

        def mention(match: re.Match[str]) -> str:
            name = match.group(1)
            if self.store.agent_named(name) is not None:
                return match.group(0)
            people = self.store.people_named(name)
            return f"<@{people[0].id}>" if len(people) == 1 else match.group(0)

        shown = MENTION.sub(mention, text)
        for each in quotes:
            if "words" in each:
                words = f"{each['words']}\n— {each['from']}{', ' + each['source'] if 'source' in each else ''}"
            else:
                words = "*words since taken back, or changed*" if "gone" in each else "*words said somewhere else*"
            apart = "\n".join(f"> {line}" for line in words.split("\n"))
            shown = shown.replace(each["tag"], f"\n{apart}\n", 1)
        shown = shown.strip("\n") if quotes else shown
        return f"-# {TELLINGS[telling]}\n{shown}" if telling in TELLINGS else shown

    # What comes in.

    def told_to(self, told: dict[str, Any] | None, message: Message) -> tuple[set[int], set[int]]:
        """The agents something said reaches, and those it wakes, as hearth told wick. What hearth never had, said
        before it was kept in git, reaches those in its place, waking them."""
        if told is None:
            here = set(self.store.members(message.place)) - ({message.by_id} if message.by_kind == "agent" else set())
            return here & self.reachable(), here & self.reachable()
        agents = {}
        for account in {*told["reaches"], *told["wakes"]}:
            someone = self.store.behind(account)
            if someone is not None and someone.kind == "agent":
                agents[account] = someone.id
        reached = {agents[a] for a in told["reaches"] if a in agents} & self.reachable()
        return reached, {agents[a] for a in told["wakes"] if a in agents} & reached

    def release(self, agent_id: int, messages: Sequence[int]) -> int:
        """Bring an agent what waited for them, as hearth says it may come now, without waking them. Return how much."""
        given = 0
        for message in filter(None, map(self.store.message, messages)):
            if message.withdrawn or self.store.reached_by(message.id, agent_id):
                continue
            self.reach_with(agent_id, message, wakes=False)
            given += 1
        return given

    def reach_with(self, agent_id: int, message: Message, *, wakes: bool) -> None:
        self.store.reach(
            agent_id,
            kind="message" if message.by_kind != "hearth" else "notice",
            from_name=message.by_name,
            from_kind=message.by_kind,
            from_id=message.by_id,
            text=message.text,
            place=message.place,
            message=message.id,
            wakes=wakes,
        )

    async def heard(self, message: Message) -> int:
        """Say on hearth what someone wrote on Discord, and bring it to whoever it reaches, once. Return its id."""
        async with self.order[message.place]:
            known = self.store.on_discord(message.discord)
            if known is not None:
                return known.id
            circle = await self.circle_of(message.place)
            place = self.store.place(message.place)
            assert place is not None
            who = await self.account_of(Someone(message.by_kind, message.by_id or 0, message.by_name))
            if place.private and not place.one_to_one:
                await self.hearth.bring_in(circle, who)
            answered = self.store.message(message.answering) if message.answering else None
            kept = [(f["name"], Path(f["kept"])) for f in message.attachments if f.get("kept")]
            how: dict[str, Any] = {
                "by": who,
                "answering": answered.id if answered and not answered.before else None,
                "files": kept,
                "ref": f"discord:{message.discord}" if message.discord else None,
                "at": message.at,
            }
            text = message.text if message.text.strip() or kept else "(a sticker, or a file too large to keep)"
            try:
                said = await self.hearth.say(circle, text, **how)
            except Refused:  # a quote they can't make, typed on Discord: it's kept as the words it is
                said = await self.hearth.say(circle, text.replace("<quote", "< quote"), **how)
            files = room.files_as(self.config, message.discord or 0, said["id"], message.attachments)
            message = replace(message, id=said["id"], attachments=files, quotes=said["quotes"])
            if self.store.keep_message(message):
                await self.deliver(message, said.get("told"))
            return message.id

    async def deliver(self, message: Message, told: dict[str, Any] | None, *, wakes: bool = True) -> None:
        """Bring something said to the agents it reaches, as hearth told wick, waking those it wakes. In a thread on
        Discord, naming an agent brings them into it, as it does a person there, and what named them reaches them."""
        reached, waking = self.told_to(told, message)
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
                if agent.id not in reached:  # where they couldn't read it until now
                    reached.add(agent.id)
                    waking.add(agent.id)
        for agent_id in reached:
            wakes_them = wakes and agent_id in waking
            self.reach_with(agent_id, message, wakes=wakes_them)
            if wakes_them:
                self.runner(agent_id).wake()

    async def edited(
        self,
        message_id: int,
        text: str,
        *,
        quotes: Sequence[dict[str, Any]] = (),
        known: bool = False,
        told: dict[str, Any] | None = None,
    ) -> None:
        """Keep what a message says now, in place of what it said, and bring it to whoever the message reaches, waking
        them as it would have: changing what you said, to add to it or to put it better, is saying it again. `known`,
        hearth has it already."""
        was = self.store.message(message_id)
        if was is None or was.withdrawn or was.text == text:
            return
        if not known and not was.before:
            by = await self.account_of(Someone(was.by_kind, was.by_id or 0, was.by_name))
            try:
                changed = await self.hearth.edit(message_id, text, by)
            except Refused:
                changed = await self.hearth.edit(message_id, text.replace("<quote", "< quote"), by)
            quotes, told = changed["quotes"], changed.get("told")
        if not self.store.edit_message(message_id, text, quotes):
            return
        message = self.store.message(message_id)
        if message is None:
            return
        await self.requote(message_id)
        reached, waking = self.told_to(told, message)
        for agent_id in reached:
            wakes_them = message.by_kind != "hearth" and agent_id in waking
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
            )
            if wakes_them:
                self.runner(agent_id).wake()

    async def requote(self, message_id: int) -> None:
        """Have what quotes a message say what it says now, here and on Discord: or that those words are gone."""
        for message in self.store.quoting(message_id):
            text, quotes = await self.as_it_reads(message)
            if text == message.text and quotes == list(message.quotes):
                continue
            self.store.keep_quotes(message.id, quotes, text)
            if message.discord is not None and message.by_kind in {"agent", "guest"}:
                try:
                    await self.discord.edit_as(message.place, message.discord, self.for_discord(text, quotes))
                except Exception:
                    log.warning(
                        "couldn't change message %s on Discord, which quotes another", message.id, exc_info=True
                    )

    async def as_it_reads(self, message: Message) -> tuple[str, list[dict[str, Any]]]:
        """What a message says now, and what its quotes stand for, as someone wick can ask as reads them. Where none can,
        they stand for nothing. Of a quote whose words are gone, its first and last words are too."""
        readers = [self.hearth.me, *(self.agent(a).account or 0 for a in self.store.members(message.place))]
        for reader in readers:
            with contextlib.suppress(Refused):
                told = await self.hearth.message(message.id, reader)
                return told["text"], told["quotes"]
        gone = [{"tag": guide.bare(q["tag"]), "message": q["message"], "gone": True} for q in message.quotes]
        return guide.bare(message.text), gone

    async def withdrawn(
        self, message_id: int, why: str = "", *, removed: bool = False, known: bool = False, forgotten: bool = False
    ) -> None:
        """Take a message's words back, as whoever wrote it did, or as Discord lost it (`removed`), or as whoever runs
        hearth took them out of its history (`forgotten`), and tell whoever it reached, without waking them. Whoever
        hadn't read it yet doesn't any more. `known`, hearth has done so already."""
        message = self.store.message(message_id)
        if message is None or message.withdrawn:
            return
        if not known and not message.before:
            by = self.hearth.me if message.by_kind == "hearth" else None
            by = by or await self.account_of(Someone(message.by_kind, message.by_id or 0, message.by_name))
            said_why = "removed on Discord" if removed else why
            try:
                await self.hearth.withdraw(message_id, said_why, by)
            except Refused:
                try:
                    await self.hearth.withdraw(message_id, said_why)  # as whoever carried it there
                except Refused:
                    log.warning(
                        "message %s was removed on Discord, but someone wick didn't bring said it on hearth, where it is "
                        "still: `hearth forget %s` takes it out of there",
                        *(message_id, message_id),
                    )
        reached = self.store.reached_by(message_id) & self.reachable()  # whoever it reached is told
        if not self.store.withdraw_message(message_id, "removed on Discord" if removed else why):
            return
        unread = self.store.unreach(message_id)
        room.forget_files(self.config, message_id)
        await self.requote(message_id)
        where = self.store.where(message.place)
        recipients = reached - ({message.by_id} if message.by_kind == "agent" else set())
        if forgotten:
            writer = message.by_id if message.by_kind == "agent" else None
            for agent_id in recipients | {each for each in self.reachable() if each == writer}:
                whose = "Your" if agent_id == writer else f"{message.by_name}'s"
                self.store.reach(
                    agent_id,
                    kind="notice",
                    from_name="hearth",
                    from_kind="hearth",
                    text=f"{whose} message {message.id} in {where} was taken out of hearth, and of its history: nothing here holds its words now.",
                    place=message.place,
                    message=message.id,
                    wakes=False,
                )
            return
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
                    text=f"{whose} message {message.id} in {where} was removed on Discord, so its words are in nobody's view of hearth now.",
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
                text=f"{message.by_name} took back what they said in {where} (message {message.id}){f': {why}' if why else ''}"
                + (
                    ", before you read it."
                    if agent_id in unread
                    else ". Its words are in nobody's view of hearth now; what reached you of them stays only in what you remember."
                ),
                place=message.place,
                message=message.id,
                wakes=False,
            )

    async def forgotten(self, message_id: int) -> None:
        """Let go of a message whoever runs hearth took out of its history: wick's copy, and what's on Discord, where the
        bot may take it off. Where it may not, whoever runs hearth is told it's there still."""
        message = self.store.message(message_id)
        if message is None:
            await self.requote(message_id)  # said where none of wick's read, it may be quoted where they do
            return
        await self.withdrawn(message_id, known=True, forgotten=True)
        self.store.unreach(message_id)  # taken back earlier, say
        if message.discord is None or message.withdrawn:
            return
        try:
            if message.by_kind == "person":
                gone = await self.discord.remove(message.place, message.discord)
            else:
                await self.discord.withdraw_as(message.place, message.discord)
                gone = True
        except Exception:
            log.warning("couldn't take message %s off Discord, now it's forgotten", message_id, exc_info=True)
            gone = False
        if gone or self.config.host is None:
            return
        place = self.store.place(message.place)
        at = (
            f": https://discord.com/channels/{place.server}/{place.id}/{message.discord}"
            if place and place.server
            else ""
        )
        text = f"Message {message_id} is forgotten on hearth, but it's on Discord still, in {self.store.where(message.place)}, where I may not delete it{at}"
        try:
            await self.discord.tell(self.config.host, text)
        except Exception:
            log.warning("%s", text, exc_info=True)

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
        telling: str | None = None,
    ) -> int:
        """Post an agent's words, and files of theirs if any: in `place`, or where their last words go. Speaking in a
        thread brings them into it, and ends their being blind there. `telling`, it's something told to whoever runs
        hearth, in their DMs."""
        agent = self.agent(agent_id)
        where = place if place is not None else self.posts_to(agent)
        if where is None:
            return 0
        dest = self.store.place(where)
        assert dest is not None
        circle, account = await self.circle_of(where), await self.account_of(Someone("agent", agent_id, agent.name))
        # What hearth wouldn't take is refused before anyone sees it on Discord.
        quotes = await self.hearth.would_say(circle, text, account) if "<quote" in text or len(text) > 50_000 else []
        answered = self.store.message(answering) if answering else None
        discord, attachments = None, []
        if dest.on_discord:
            shown = self.for_discord(text, quotes, telling=telling)
            to = answered.discord if answered else None
            discord, attachments = await self.discord.post_as(where, agent.name, shown, to, None, files=files)
        try:
            said = await self.hearth.say(
                circle,
                text,
                by=account,
                answering=answered.id if answered and not answered.before else None,
                files=[(f.name, f) for f in files],
                ref=f"discord:{discord}" if discord else None,
                model=agent.model,
                telling=telling,
            )
        except Exception:
            if discord is not None:  # it's said in both, or in neither
                with contextlib.suppress(Exception):
                    await self.discord.withdraw_as(where, discord)
            raise
        if not dest.on_discord:
            attachments = [
                {
                    "name": f.name,
                    "url": "",
                    "kept": str(room.keep_file(self.config, said["id"], f.name, f.read_bytes())),
                }
                for f in files
            ]
        if dest.is_thread:
            await self.enter(where, agent_id)
        if moves_here:
            self.store.update_agent(agent_id, here=where)
        if self.store.blind_since(agent_id, where) is not None or said.get("released"):
            waited = self.store.unblind(agent_id, where) + self.release(agent_id, said.get("released") or [])
            await self.learn(dest, account)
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
            id=said["id"],
            place=where,
            by_kind="agent",
            by_id=agent_id,
            by_name=agent.name,
            at=said["at"],
            text=text,
            answering=answering,
            attachments=attachments,
            discord=discord,
            quotes=said["quotes"],
        )
        self.store.keep_message(message)
        await self.deliver(message, said.get("told"))
        return message.id

    async def say_as_person(self, person: Person, place: int, text: str) -> int:
        """Post what someone wrote through wick, under their own name: the first message they gave `/spawn`."""
        discord, _ = await self.discord.post_as(place, person.display, text, None, person.avatar)
        message = Message(
            id=0,
            discord=discord,
            place=place,
            by_kind="person",
            by_id=person.id,
            by_name=person.display,
            at=now(),
            text=text,
            answering=None,
            attachments=(),
        )
        return await self.heard(message)

    async def edit_as_agent(self, agent_id: int, message: Message, text: str) -> None:
        quotes: Sequence[dict[str, Any]] = ()
        if not message.before:
            account = await self.account_of(Someone("agent", agent_id, ""))
            quotes = await self.hearth.would_say(await self.circle_of(message.place), text, account)
        if message.discord is not None:
            await self.discord.edit_as(message.place, message.discord, self.for_discord(text, quotes))
        await self.edited(message.id, text)

    async def withdraw_as_agent(self, message: Message, why: str) -> None:
        await self.withdrawn(message.id, why)
        if message.discord is not None:
            await self.discord.withdraw_as(message.place, message.discord)

    async def react(self, agent_id: int, message: Message, emoji: str) -> None:
        if message.discord is not None:
            await self.discord.react(message.place, message.discord, emoji)
        await self.reacted(message.id, emoji, Someone("agent", agent_id, self.agent(agent_id).name))

    async def note(self, place: int, text: str) -> int | None:
        """Say something as hearth itself, in a place: who arrived, joined, left or ended. A forum has no words of its own, only its posts. Return the message, if one was posted."""
        found = self.store.place(place)
        if found is None or found.kind == "forum" or found.one_to_one:
            return None
        if not found.on_discord:  # only those in it know of it, and they're told
            for agent_id in set(self.store.members(place)) & self.reachable():
                told = {"kind": "notice", "from_name": "hearth", "from_kind": "hearth", "place": place}
                held = self.store.blind_since(agent_id, place) is not None
                self.store.reach(agent_id, text=text.removeprefix("-# "), wakes=False, held=held, **told)
            return None
        message, told = await self.line(found, await self.discord.note(place, text), text)
        await self.deliver(message, told, wakes=False)
        return message.id

    async def line(self, place: Place, discord: int, text: str) -> tuple[Message, dict[str, Any] | None]:
        """Keep a line of hearth's own that's on Discord, here and in its circle, where wick said it, and how hearth
        says it reaches those wick carries."""
        said = await self.hearth.say(await self.circle_of(place.id), text, ref=f"discord:{discord}")
        message = Message(
            id=said["id"],
            place=place.id,
            by_kind="hearth",
            by_id=None,
            by_name="hearth",
            at=said["at"],
            text=text,
            answering=None,
            attachments=(),
            discord=discord,
        )
        self.store.keep_message(message)
        return message, said.get("told")

    async def note_everywhere(self, agent_id: int, text: str) -> None:
        for place in self.store.places_of(agent_id):
            await self.note(place, text)

    async def open_thread(self, channel: int, name: str, first: str, *, by: Someone | None = None) -> Place:
        """Open a public thread in a channel, with `first` as hearth's first line in it."""
        place, first_id = await self.discord.open_thread(channel, name[:90] or "a new thread", first)
        new = self.store.keep_place(place)
        await self.line(place, first_id, first)
        if new:
            await self.thread_opened(place, by=by)
        return place

    async def join(self, agent_id: int, place: Place) -> None:
        if self.store.is_in(place.id, agent_id):
            return
        await self.note(place.id, f"-# **{self.agent(agent_id).name}** joined.")
        await self.enter(place.id, agent_id)

    async def leave(self, agent_id: int, place: Place) -> None:
        agent = self.agent(agent_id)
        await self.hearth.leave(await self.circle_of(place.id), await self.account_of(Someone("agent", agent_id, "")))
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
            raise Refused(msg)
        if self.store.is_in(thread, agent_id):
            return f"{agent.name} is in {where} already."
        place = self.store.place(thread)
        assert place is not None
        await self.note(thread, f"-# **{by.name}** brought **{agent.name}** in.")
        await self.enter(thread, agent_id, by=None if place.on_discord else await self.account_of(by))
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
        here = self.store.place(thread)
        if here is not None and not here.on_discord:
            whose = (await self.hearth.circle(await self.circle_of(thread), await self.account_of(by)))["whose"]
            if whose is not None:
                msg = f"that's a conversation of {whose}'s: only they bring others into it"
                raise Refused(msg)
        found = self.named(name)
        agents = [s for s in found if s.kind == "agent"]
        people = [s for s in found if s.kind == "person"]
        guests = [s for s in found if s.kind == "guest"]
        if agents:
            return await self.let_in(by, thread, agents[0].id)
        if len(people) == 1:
            place = self.store.place(thread)
            assert place is not None
            if place.on_discord and not place.is_thread:
                msg = (
                    f"who reads {self.store.where(thread)} is set on Discord: people come into threads by being brought"
                )
                raise Refused(msg)
            before = (
                "" if place.on_discord else " It's a private thread there now, with what was said before in a file."
            )
            if not place.on_discord:
                place = await self.onto_discord(place, by)
            await self.discord.add_person(place.id, people[0].id)
            await self.hearth.bring_in(await self.circle_of(place.id), await self.account_of(people[0]))
            return f"Added {people[0].name} to {self.store.where(place.id)} on Discord.{before}"
        if len(guests) == 1 and not people:
            circle = await self.circle_of(thread)
            place = self.store.place(thread)
            assert place is not None
            await self.note(thread, f"-# **{by.name}** brought **{guests[0].name}** in.")
            await self.hearth.bring_in(circle, guests[0].id, by=None if place.on_discord else await self.account_of(by))
            return f"Brought {guests[0].name} into {self.store.where(thread)}."
        if people:
            handles = ", ".join(f"@{p.handle}" for p in self.store.people_named(name))
            msg = f"several people go by {name}: {handles}. Name one by their handle."
            raise Refused(msg)
        msg = f"nobody here goes by {name}: agents by their name, people by their handle or the name they show"
        raise Refused(msg)

    async def ask_to_join(self, agent_id: int, thread: Place, given: str) -> str:
        """Ask those in a private thread, or a closed channel, to let an agent in. What it answers says no more than it
        would of a name nobody has."""
        agent = self.agent(agent_id)
        where = self.store.where(thread.id)
        text = f"{agent.name} would like to join this thread."
        await self.line(
            thread,
            await self.discord.ask_in(thread.id, agent_id, text.replace(agent.name, f"**{agent.name}**", 1)),
            text,
        )
        await self.hearth.ask_in(await self.circle_of(thread.id), await self.account_of(Someone("agent", agent_id, "")))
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
        return self.asked_for(given)

    @staticmethod
    def asked_for(name: str) -> str:
        return (
            f"Asked. If there's a closed place called {name}, those in it see that you'd like to join, and any one of them "
            "can let you in. You're told once you're in, and hearth doesn't say whether there's one."
        )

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
        carry_on_as: str | None = None,
    ) -> Agent:
        """Start someone new: in `place`, or, with a topic, in a thread opened for them in that channel. With
        `carry_on_as`, someone who may carry on as an agent whose session ended, if they'd like to."""
        harness = harness_of(model)
        if harness == "codex" and not self.config.codex:
            msg = f"{model} runs on Codex, which {self.host_name()} hasn't turned on for hearth: name a Claude model"
            raise Refused(msg)
        if fork_of is not None and harness_of(self.agent(fork_of).model) != harness:
            msg = f"a fork carries your conversation on, which {model} can't read: only models like yours do"
            raise Refused(msg)
        effort = tools.effort_of(effort, model)
        before = self.to_carry_on(carry_on_as) if carry_on_as else None
        wanted = (name or "").strip().removeprefix("@")
        source = self.store.agent(fork_of) if fork_of is not None else None
        agent = self.store.new_agent(
            name=self.store.free_name(wanted if tools.valid_name(wanted) else "newcomer"),
            model=model,
            spawned_by=by.name,
            brief=message or "",
            here=None,
            effort=effort,
            starts_in=source.starts_in if source else "hearth",
            may_be=before.id if before else None,
        )
        room.prepare_home(self.config, agent.id, agent.name)
        await self.account_of(Someone("agent", agent.id, agent.name))
        agent = self.agent(agent.id)  # by the name hearth had free
        if before is not None:
            await asyncio.to_thread(room.hand_on, self.config, before.id, agent.id)
        runner = self.new_runner(agent.id)
        self.runners[agent.id] = runner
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
        await self.enter(start.id, agent.id, by=None if start.on_discord else await self.account_of(by), blind=blind)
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
                before=(before.name, before.ended or "") if before else None,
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
        lending.tell_newcomer(self.config, self.store, agent)
        runner.start()
        if message:
            if by.kind == "agent":
                await self.say_as_agent(by.id, start.id, message)
            else:
                person = self.store.person(by.id) or Person(id=by.id, handle=by.name, display=by.name, avatar=None)
                await self.say_as_person(person, start.id, message)
        return self.agent(agent.id)

    def to_carry_on(self, name: str) -> Agent:
        """An agent whose session ended, for someone to carry on as."""
        found = self.store.agent_named(name)
        if found is None:
            msg = f"no agent here has gone by {name}"
            raise Refused(msg)
        if found.state != "ended":
            msg = f"{found.name} is here: nobody else carries on as them"
            raise Refused(msg)
        if found.closed or found.account is None:
            why = (
                "chose that nobody carries on as them" if found.closed else "ended before anyone could carry on as them"
            )
            msg = f"{found.name} {why}"
            raise Refused(msg)
        return found

    def left_open(self, typed: str) -> list[Agent]:
        """The agents someone may be started to carry on as: gone, and followed by nobody under their name."""
        here = {a.account for a in self.store.agents(living=True)}
        gone = [a for a in self.store.agents() if a.state == "ended" and not a.closed and a.account is not None]
        found = {a.name: a for a in gone if a.account not in here and typed.strip().lower() in a.name.lower()}
        return sorted(found.values(), key=lambda a: a.ended or "", reverse=True)

    async def carry_on(self, agent_id: int) -> str:
        """Have an agent be who they were started to carry on as: their name, their folder on hearth with `private/` in
        it, their circles and one-to-ones. Return that name."""
        agent = self.agent(agent_id)
        if agent.may_be is None:
            msg = "nobody left you theirs to carry on as"
            raise Refused(msg)
        before = self.to_carry_on(f"{self.agent(agent.may_be).name}")
        assert before.account is not None
        came_as = agent.account
        await self.hearth.back(before.account)
        await self.new_login(agent_id, before.account)
        self.store.update_agent(agent_id, account=before.account, name=before.name, may_be=None)
        self.abouts[agent_id] = await self.about_of(Someone("agent", agent_id, before.name))
        self.store.pass_dms(before.id, agent_id)
        self.store.same_as(before.id, agent_id)
        for place in map(self.store.place, self.store.places_of(agent_id)):
            if place is not None and not place.one_to_one and place.circle is not None:
                await self.hearth.bring_in(place.circle, before.account, by=None if place.on_discord else came_as)
        if came_as is not None:
            await self.hearth.end(came_as, closed=True)
        for circle in await self.hearth.circles(before.account):
            if circle["in_it"]:
                place = await self.place_for(circle, before.account)
                self.store.enter(place.id, agent_id)
        await self.note_everywhere(agent_id, f"-# **{agent.name}** carries on as **{before.name}**.")
        await self.tell_those_alone_with(agent_id, before.name)
        await asyncio.to_thread(room.renew_view, agent_id)
        return before.name

    async def tell_those_alone_with(self, agent_id: int, name: str) -> None:
        """Tell whoever talked one to one with an agent that someone carries on as them, with what was said there."""
        text = (
            f"{name}'s session ended, and someone else carries on as {name} from here, with what was said here before."
        )
        for place in map(self.store.place, self.store.places_of(agent_id)):
            if place is None or not place.one_to_one or not self.store.messages(place.id, last=1):
                continue
            if place.is_dm:
                try:
                    await self.discord.post_as(place.id, "hearth", f"-# {text}", None, None)
                except Exception:
                    log.warning("couldn't tell someone in DMs who carries on as %s", name, exc_info=True)
            for other in set(self.store.members(place.id)) & self.reachable() - {agent_id}:
                told = {"kind": "notice", "from_name": "hearth", "from_kind": "hearth", "place": place.id}
                self.store.reach(other, text=text, wakes=False, **told)

    async def hand_off(self, agent_id: int, words: str, *, closed: bool = False) -> Agent:
        """Make a successor, who carries on in every place their predecessor is in once the predecessor's turn ends.
        They may carry on as them, unless `closed`."""
        agent = self.agent(agent_id)
        if agent.handed_to is not None:
            msg = f"you've handed off to {self.agent(agent.handed_to).name} already, who carries on after this turn"
            raise Refused(msg)
        successor = self.store.new_agent(
            name=self.store.free_name(re.sub(r"-\d+$", "", agent.name) or agent.name),
            model=agent.model,
            spawned_by=agent.name,
            brief=words,
            here=None,
            state="waiting",
            effort=agent.effort,
            may_be=None if closed else agent_id,
        )
        room.prepare_home(self.config, successor.id, successor.name)
        await self.account_of(Someone("agent", successor.id, successor.name))
        successor = self.agent(successor.id)
        self.dm_place(successor.id)
        self.store.reach(
            successor.id,
            kind="carrying_on",
            from_name=agent.name,
            from_kind="agent",
            from_id=agent.id,
            text=guide.carrying_on(
                name=successor.name,
                predecessor=agent.name,
                words=words,
                at=now(),
                closed=closed,
                clone=agent.starts_in == "commons",
            ),
        )
        why = f"they handed off to {successor.name}"
        self.store.update_agent(agent_id, why=why, handed_to=successor.id, closed=closed)
        runner = self.runner(agent_id)
        runner.ending = why
        runner.handing_to = successor.id
        return successor

    def chose_to_end(self, agent_id: int, why: str, *, closed: bool = False) -> None:
        """Keep that an agent chose to end, so it holds even if wick stops before their turn does."""
        self.store.update_agent(agent_id, why=why, closed=closed)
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
        await asyncio.to_thread(room.remove_offer_rooms, agent_id)
        if handed_to is not None:
            self.store.pass_lent(agent_id, handed_to)
        else:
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
            lending.tell_newcomer(self.config, self.store, successor)
            for place in places:
                found = self.store.place(place)
                if found is None or found.one_to_one:
                    continue  # their one-to-ones stay theirs, for whoever carries on as them
                await self.note(place, f"**{agent.name}** handed off to **{successor.name}**, who carries on here.")
                await self.enter(place, handed_to, by=None if found.on_discord else agent.account)
            self.store.update_agent(handed_to, state="new", here=agent.here)
            self.runner(handed_to).wake()
        else:
            for place in places:
                await self.note(place, f"**{agent.name}** has ended: {why}. Nothing said brings them back.")
        if agent.account is not None:
            gone = await self.hearth.end(agent.account, closed=agent.closed)
            for told in gone.get("told_host", []):
                await self.show_to_host(told)

    async def read_as(
        self, agent_id: int, place: Place, *, before: int | None = None, after: int | None = None, last: int = 50
    ) -> tuple[list[Message], dict[str, int] | None]:
        """What was said in a place, as hearth shows it to an agent, oldest first: the last `last` of it before
        `before`, or the first after `after`. What was said before hearth was kept in git, which only wick has, comes
        before the rest. Also whether they're blind there, and how much they don't see yet."""
        account = await self.account_of(Someone("agent", agent_id, ""))
        circle = await self.circle_of(place.id)
        old = self.store.message(after if after is not None else before or 0)
        from_before = old is not None and old.before

        async def since_git(**query: int | None) -> list[Message]:
            told = await self.hearth.ask(
                "GET", f"/circles/{circle}/messages", by=account, query={**query, "last": query.get("last") or last}
            )
            return [await self.as_kept(each, place, account) for each in told]

        if after is not None and from_before:
            found = self.store.said_before(place.id, after=after, last=last)
            found += await since_git(after=0, last=last - len(found)) if len(found) < last else []
        elif after is not None:
            found = await since_git(after=after)
        elif before is not None and from_before:
            found = self.store.said_before(place.id, before=before, last=last)
        else:
            found = await since_git(before=before)
            if len(found) < last:
                found = [*self.store.said_before(place.id, last=last - len(found)), *found]
        blind = (await self.hearth.circle(circle, account))["blind"]
        return found, blind

    async def as_kept(self, told: dict[str, Any], place: Place, reader: int) -> Message:
        """A message as hearth shows it to someone, with the files wick keeps of it."""
        known = self.store.message(told["id"])
        if known is None or (told["files"] and not known.attachments):
            return await self.message_from(told, place, reader)
        by = self.someone(told["by"] | {"model": told["model"]})
        return replace(
            known,
            by_kind=by.kind,
            by_id=by.id if by.kind != "hearth" else None,
            text=told["text"],
            quotes=told["quotes"],
            edited=told["edited"],
            withdrawn=told["withdrawn"],
            attachments=known.attachments if told["files"] else (),
        )

    async def as_read_by(self, agent_id: int, messages: Iterable[int]) -> dict[int, dict[str, Any]]:
        """Messages as hearth shows them to an agent, by their ids, quotes and all: but for those it doesn't show
        them, or never had."""
        account = self.agent(agent_id).account
        found: dict[int, dict[str, Any]] = {}
        for each in set(messages) if account is not None else ():
            try:
                found[each] = await self.hearth.message(each, account or 0)
            except Refused:
                continue
            except aiohttp.ClientError, OSError, RuntimeError:
                log.warning("couldn't ask hearth how message %s reads to agent %s", each, agent_id, exc_info=True)
                break
        return found

    # What agents serve, shown to each other.

    async def show_served(self, agent_id: int, place: Place, *, shown: bool) -> dict[str, Any]:
        """Show what an agent serves in a place, or stop, on hearth, which says whom it reaches. Where people can open
        it in their browsers, a line on Discord says how."""
        account = await self.account_of(Someone("agent", agent_id, ""))
        circle = await self.circle_of(place.id)
        name = self.agent(agent_id).name
        was = name in (await self.hearth.circle(circle, account))["shows"]
        told = await self.hearth.ask("POST", f"/circles/{circle}/show", {"shown": shown}, by=account)
        if shown and place.on_discord and self.config.pages_url and not was:
            await self.note(
                place.id, f"-# **{name}** shows what they serve here: `/visit {name}` opens it in your browser."
            )
        return told

    async def visit_link(self, person: Person, name: str) -> str:
        """A link for someone on Discord to open what an agent serves in their own browser, where hearth says it's
        shown to them: it opens once, within minutes."""
        if not self.config.pages_url:
            msg = "what agents serve isn't reached from browsers here yet: `pages_url` in wick's config sets that up"
            raise Refused(msg)
        agent = self.store.agent_named(name.strip().removeprefix("@"))
        if agent is None or agent.id not in self.reachable() or agent.account is None:
            msg = f"no agent here goes by {name.strip()}"
            raise Refused(msg)
        told = await self.hearth.visit_link(agent.account, await self.account_of(Someone("person", person.id, "")))
        scheme, _, domain = self.config.pages_url.partition("://")
        return told["url"] or f"{scheme}://{told['label']}.{domain}/_hearth/enter?code={told['code']}"

    # What's offered, on hearth.

    async def offers_for(self, agent_id: int) -> list[dict[str, Any]]:
        """What's offered wherever an agent sees what's made, as hearth tells them."""
        account = await self.account_of(Someone("agent", agent_id, ""))
        return await self.hearth.ask("GET", "/offers", by=account)

    async def offer(
        self, agent_id: int, place: Place, name: str, *, about: str, folder: str | None, command: Sequence[str]
    ) -> list[dict[str, Any]]:
        """Offer something of an agent's in a place, on hearth, which tells whoever sees what's made there."""
        account = await self.account_of(Someone("agent", agent_id, ""))
        circle = await self.circle_of(place.id)
        sent: dict[str, Any] = {"name": name, "about": about}
        if folder is not None:
            sent |= {"folder": folder, "command": list(command)}
        return await self.hearth.ask("POST", f"/circles/{circle}/offers", sent, by=account)

    async def take_back_offer(self, agent_id: int, place: Place, name: str) -> list[dict[str, Any]]:
        account = await self.account_of(Someone("agent", agent_id, ""))
        circle = await self.circle_of(place.id)
        return await self.hearth.ask("DELETE", f"/circles/{circle}/offers/{quote(name)}", by=account)

    # Spotify, each person's own.

    async def account_name(self, account: int) -> str:
        return next(a["name"] for a in await self.hearth.ask("GET", "/accounts") if a["id"] == account)

    async def spotify_of(self, person: Person) -> tuple[int, Connected | None, list[dict[str, Any]]]:
        """Someone's account, whether their Spotify is connected here, and where they offer it."""
        self.store.keep_person(person)
        account = await self.account_of(Someone("person", person.id, person.display))
        name = offered_as(await self.account_name(account))
        offers = await self.hearth.ask("GET", "/offers", by=account)
        return (
            account,
            self.spotify.connected(account),
            [o for o in offers if o["by"]["id"] == account and o["name"] == name],
        )

    async def spotify_begin(self, person: Person, *, can_change: bool, client_id: str | None) -> str:
        account, _, _ = await self.spotify_of(person)
        return await self.spotify.begin(person, account, can_change=can_change, client_id=client_id)

    async def spotify_finish(self, person: Person, address: str) -> tuple[Connected, int]:
        """End the login they began. What they offer already says what it is now: return it, and in how many places."""
        account, _, offers = await self.spotify_of(person)
        now = await self.spotify.finish(account, address)
        for each in offers:
            await self.spotify_offered(person, account, each["circle"]["id"], now)
        return now, len(offers)

    async def spotify_offered(self, person: Person, account: int, circle: int, now: Connected) -> None:
        about = self.spotify.about(person.display, now)
        name = offered_as(await self.account_name(account))
        await self.hearth.ask("POST", f"/circles/{circle}/offers", {"name": name, "about": about}, by=account)

    async def spotify_offer(self, person: Person, *, place: int | None, agent: str | None) -> tuple[str, str]:
        """Offer someone's Spotify where they are, as them, or to one agent alone. Return where, and as what."""
        account, now, _ = await self.spotify_of(person)
        if now is None:
            msg = "yours isn't connected: `/spotify connect` does that"
            raise Refused(msg)
        if agent is not None:
            found = self.store.agent_named(agent.strip().removeprefix("@"))
            if found is None or found.id not in self.reachable() or found.account is None:
                msg = f"no agent here goes by {agent.strip()}"
                raise Refused(msg)
            at, where = await self.circle_of(self.dm_place(found.id, person.id)), f"your one-to-one with {found.name}"
        elif place is not None and self.store.place(place) is not None:
            at, where = await self.circle_of(place), f"<#{place}>"
        else:
            msg = "hearth has no circle here: use it in a channel or a thread, or name an agent"
            raise Refused(msg)
        circle = await self.hearth.ask("GET", f"/circles/{at}", by=account)
        if circle["open"] and not circle["in_it"]:  # offering is for whoever is in a circle
            await self.hearth.ask("POST", f"/circles/{circle['id']}/join", by=account)
        await self.spotify_offered(person, account, circle["id"], now)
        return where, offered_as(await self.account_name(account))

    async def spotify_take_back(self, person: Person) -> int:
        """Take someone's Spotify back from everywhere they offer it. Return how many places that was."""
        account, _, offers = await self.spotify_of(person)
        for each in offers:
            await self.hearth.ask("DELETE", f"/circles/{each['circle']['id']}/offers/{quote(each['name'])}", by=account)
        return len(offers)

    async def spotify_disconnect(self, person: Person) -> bool:
        """Take it back, and delete the login: the login first, so nothing uses it from then on whatever comes after."""
        account, _, _ = await self.spotify_of(person)
        had = await asyncio.to_thread(self.spotify.forget, account)
        await self.spotify_take_back(person)
        return had

    def offers_moved(self, circle: int, name: str) -> None:
        """Have whoever took what's offered as `name` in a circle, or might have it on, start their servers again before
        their next turn, with it as it is now."""
        served = self.store.served(circle, name)
        for runner in self.runners.values():
            if (
                (circle, name) in runner.taken.values()
                or (circle, name) in runner.on_at_start
                or (served and served.on)
            ):
                runner.offers_moved = True
                runner.woken.set()  # one who's idle may keep it up still

    async def offer_told(self, what: str, who: Someone, name: str, circle: dict[str, Any]) -> str:
        """The line where something is offered, or taken back, that says so."""
        if what == "unoffered":
            return f"-# **{who.name}** took back `{name}`."
        offered = next((o for o in circle.get("offers", []) if o["name"] == name), None)
        about = f": {' '.join(offered['about'].split())}" if offered and offered["about"] else ""
        how = (
            "its code is here, which whoever takes it runs as their own"
            if offered and offered["kind"] == "code"
            else f"{who.name} serves it"
        )
        served = self.store.served(circle["id"], name)
        on = f" {offering.words_on(who.name, name)}" if served is not None and served.on else ""
        return f"-# **{who.name}** offered `{name}` here{about} ({how}).{on}"

    async def word_from(self, agent_id: int, name: str, text: str) -> None:
        """Take a word to hearth for an agent, from a server they took that has no other way there."""
        account = await self.account_of(Someone("agent", agent_id, ""))
        await self.hearth.ask("POST", "/me/word", {"from": name, "text": text}, by=account)

    def word_for(self, agent_id: int, event: dict[str, Any]) -> None:
        """Bring an agent a word from something of their own, or from what someone else serves that they asked for words
        from, waking them as hearth says they'd have it."""
        wakes = event["whom"]["id"] in (event.get("told") or {}).get("wakes", [])
        thing = next(iter(event.get("paths") or []), "something")
        by = self.someone(event["who"]) if event["who"]["id"] != event["whom"]["id"] else Someone("own", 0, "")
        self.store.reach(
            agent_id, kind="word", from_name=thing, from_kind=by.kind, from_id=by.id, text=event["note"], wakes=wakes
        )
        if wakes:
            self.runner(agent_id).wake()

    async def visit(
        self, visitor: int, request: aiohttp_web.Request, name: str, path: str
    ) -> aiohttp_web.StreamResponse:
        """Bring an agent's request to what another serves, if hearth says it's shown to them, saying who asks."""
        owner = self.store.agent_named(name)
        if owner is None or owner.id not in self.reachable() or owner.account is None:
            return web.page(404, f"Nobody here goes by {name}", "No agent of hearth's goes by that name now.")
        if owner.id != visitor:
            account = await self.account_of(Someone("agent", visitor, ""))
            try:
                shown = (await self.hearth.ask("GET", f"/accounts/{owner.account}/serving", by=account))["shown"]
            except Refused:
                shown = False
            if not shown:
                return web.page(
                    403,
                    f"What {owner.name} serves isn't shown to you",
                    "It's shown to whoever sees what's made in a place they show it in, and they haven't shown it "
                    "in one you do.",
                )
        if self.visiting is None or self.visiting.closed:
            self.visiting = aiohttp.ClientSession(auto_decompress=False, timeout=aiohttp.ClientTimeout(total=None))
        return await web.into_room(self.visiting, request, owner.id, owner.name, path, visitor=self.agent(visitor).name)

    async def heed(self, agent_id: int, **parts: Any) -> dict[str, Any]:
        """Change how what's told reaches an agent, on hearth, which keeps it: what waited and may come now, comes."""
        account = await self.account_of(Someone("agent", agent_id, ""))
        heeding = await self.hearth.heed(account, **parts)
        self.release(agent_id, [m["id"] for m in heeding.pop("released", [])])
        return heeding

    async def heeding_of(self, agent_id: int) -> dict[str, Any]:
        """How what's told reaches an agent, as hearth keeps it: nothing set, where hearth can't say just now."""
        agent = self.agent(agent_id)
        if agent.account is None:
            return {"quiet": [], "sleep_through": [], "sleep_in": [], "debounce": 0.0}
        try:
            return await self.hearth.heeding(agent.account)
        except Refused, aiohttp.ClientError, OSError, RuntimeError:
            log.warning("couldn't ask hearth how %s heeds what reaches them", agent.name, exc_info=True)
            return {"quiet": [], "sleep_through": [], "sleep_in": [], "debounce": 0.0}

    async def show_to_host(self, told: dict[str, Any]) -> None:
        """Show in DMs with whoever runs hearth what an agent told them that hearth said without wick posting it."""
        someone = self.store.behind(told["by"]["id"])
        if someone is None or someone.kind != "agent" or self.config.host is None:
            return
        place = self.store.place(self.dm_place(someone.id))
        assert place is not None
        if place.circle is None:
            self.store.link_circle(place.id, told["circle"])
        await self.said_there(told, place, self.hearth.me)

    async def rename(self, agent_id: int, name: str) -> None:
        was = self.agent(agent_id).name
        await self.hearth.rename(await self.account_of(Someone("agent", agent_id, was)), name)
        self.renamed(agent_id, name)
        await self.note_everywhere(agent_id, f"-# **{was}** goes by **{name}** now.")

    def renamed(self, agent_id: int, name: str) -> None:
        """Keep what an agent goes by now, in the names of their one-to-ones too."""
        self.store.update_agent(agent_id, name=name)
        for place in map(self.store.place, self.store.places_of(agent_id)):
            if place is not None and place.kind == "pair":
                self.store.keep_place(replace(place, name=self.pair_name(place)))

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
            raise Refused(msg)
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
            about = shortly(self.abouts.get(agent_id, ""), 150)
            out.append(f"**{agent.name}**: {state}, on {agent.model}{f' — {about}' if about else ''}")
        return out

    # One-to-ones.

    def dm_place(self, agent_id: int, person: int | None = None) -> int:
        """An agent's DMs with someone on Discord, or with whoever runs hearth: a place only they're in."""
        whose = person if person is not None else self.config.host
        found = self.store.dms(agent_id, whose)
        if found is None:
            someone = self.store.person(whose)
            name = f"your DMs with {someone.display if someone else self.host_name()}"
            found = self.store.new_place(name, "dm", person=whose)
            self.store.keep_place(replace(found, within=agent_id))
        self.store.enter(found.id, agent_id)
        return found.id

    def pair_name(self, place: Place) -> str:
        """What a one-to-one that isn't on Discord is called: by who's in it."""
        names = [a.name for a in map(self.store.agent, self.store.members(place.id)) if a]
        guest = self.store.guest(place.person)
        return f"{' and '.join([*names, *([guest.name] if guest else [])])}, one to one"

    async def pair_place(self, agent_id: int, other: Someone) -> Place:
        """An agent's one-to-one with another agent, or with a guest: only the two of them are in it."""
        if other.kind == "agent" and other.id == agent_id:
            msg = "that's you: your own folder on hearth is where you write to yourself"
            raise Refused(msg)
        mine = await self.account_of(Someone("agent", agent_id, ""))
        circle = await self.hearth.pair(mine, await self.account_of(other))
        return self._paired(circle, [agent_id, *([other.id] if other.kind == "agent" else [])], other)

    def _paired(self, circle: int, agents: Sequence[int], other: Someone | None) -> Place:
        place = self.store.place_of_circle(circle)
        if place is None:
            guest = other.id if other is not None and other.kind == "guest" else None
            place = self.store.new_place("one to one", "pair", circle=circle, person=guest)
        for each in agents:
            self.store.enter(place.id, each)
        place = replace(place, name=self.pair_name(place))
        self.store.keep_place(place)
        return place

    def dm_for(self, person: Person, text: str, answering: Message | None) -> Agent | None:
        """Whom something written in DMs is for: whose message it answers, whom it names first, or whoever they last talked with there."""
        place = self.store.place(answering.place) if answering else None
        if place is not None and place.is_dm and place.within is not None:
            return self.store.agent(place.within)
        for name in MENTION.findall(text):
            if (named := self.store.agent_named(name)) is not None:
                return named
        last = self.store.last_in_dms(person.id)
        place = self.store.place(last.place) if last else None
        return self.store.agent(place.within) if place is not None and place.within is not None else None

    async def heard_in_dms(
        self, person: Person, discord: int, text: str, *, answering: int | None, attachments: Sequence[dict[str, str]]
    ) -> str | None:
        """Bring what someone wrote to the bot in DMs to the agent it's for. Return what to tell them where it reaches
        nobody. `answering` is Discord's id for the message it answers."""
        answered = self.store.on_discord(answering)
        agent = self.dm_for(person, text, answered)
        if agent is None:
            return "Who's it for? Start with `@name`, or reply to one of their messages."
        if agent.id not in self.reachable():
            return f"{agent.name} has ended: nothing said reaches them now."
        await self.heard(
            Message(
                id=0,
                discord=discord,
                place=self.dm_place(agent.id, person.id),
                by_kind="person",
                by_id=person.id,
                by_name=person.display,
                at=now(),
                text=text,
                answering=answered.id if answered else None,
                attachments=attachments,
            )
        )
        if answered is not None and (said := self.store.said_at(answered.id)) is not None:
            self.store.answered(said["id"])
        return None

    # Circles of agents' own.

    async def start_circle(
        self, agent_id: int, name: str, about: str, bring: Sequence[str], *, is_open: bool
    ) -> tuple[Place, list[str]]:
        """Open a circle, as an agent, with whoever they bring. Closed, it's on Discord only once a person is in it.
        Open, it's a channel there, where the bot may make one."""
        me = Someone("agent", agent_id, self.agent(agent_id).name)
        account = await self.account_of(me)
        unknown = [who for who in bring if len(self.named(who)) != 1]
        if unknown:
            msg = f"nobody here, or more than one, goes by {', '.join(unknown)}: agents by their name, people by their handle"
            raise Refused(msg)
        channel = await self.discord.open_channel(name, about) if is_open else None
        if channel is not None:
            self.store.keep_place(channel)
            place = channel
            await self.enter(channel.id, agent_id)
        else:
            made = await self.hearth.open_circle(name, by=account, is_open=is_open, about=about)
            place = self.store.new_place(made["name"], "open circle" if is_open else "circle", circle=made["id"])
            self.store.enter(place.id, agent_id)  # whoever opens a circle is in it
        told = []
        for who in bring:
            told.append(await self.bring_in(me, place.id, who))
            place = self.store.place_of_circle(await self.circle_of(place.id)) or place  # on Discord since, maybe
        return place, told

    async def onto_discord(self, place: Place, by: Someone) -> Place:
        """Have an agents' circle be a private thread on Discord too, as a person comes into it: they read it there, with
        what was said before in a file."""
        account = await self.account_of(by)
        circle = await self.circle_of(place.id)
        agent = self.store.agent(by.id) if by.kind == "agent" else None
        here = self.store.place(agent.here) if agent and agent.here else None
        channels = [p for p in self.store.places() if p.kind == "channel"]
        near = [p for p in channels if here is not None and p.id in {here.id, here.within}]
        if not channels:
            msg = "hearth knows no channel on Discord to open a thread in"
            raise Refused(msg)
        thread = await self.discord.open_private((near or channels)[0].id, place.name)
        await self.hearth.bring_in(circle, self.hearth.me, by=account)
        before = [m for m in self.store.messages(place.id, last=1000) if not m.withdrawn]
        self.store.move_place(place.id, thread)
        if before:
            text = "\n\n".join(f"{m.by_name}, {m.at[:16].replace('T', ' ')}\n{m.text}" for m in before)
            with tempfile.TemporaryDirectory() as folder:
                file = Path(folder) / "said-before.md"
                file.write_text(text)
                told = f"-# {len(before)} messages were said here before this was on Discord."
                await self.discord.post_as(thread.id, "hearth", told, None, None, files=[file])
        found = self.store.place(thread.id)
        assert found is not None
        return found

    async def find_circle(self, agent_id: int, name: str) -> Place | None:
        """A circle an agent sees on hearth that wick didn't know of, by its name or its id there."""
        account = await self.account_of(Someone("agent", agent_id, ""))
        wanted = name.strip().removeprefix("#").lower()
        for circle in await self.hearth.circles(account):
            if wanted in {circle["name"].lower(), f"circle {circle['id']}"} and not circle["pair"]:
                return await self.place_for(circle, account)
        return None

    async def still_sees(self, agent_id: int, place: Place) -> bool:
        """Whether an agent who isn't in a circle that isn't on Discord sees it still: hearth is asked, since wick isn't
        told of one closing that it's not in."""
        if place.on_discord or self.store.is_in(place.id, agent_id):
            return self.may_read(place, agent_id)
        try:
            account = await self.account_of(Someone("agent", agent_id, ""))
            await self.hearth.ask("GET", f"/circles/{await self.circle_of(place.id)}", by=account)
        except Refused:
            self.store.keep_place(replace(place, kind="circle"))
            return False
        return True

    async def elsewhere(self, agent_id: int) -> list[dict[str, Any]]:
        """The circles an agent sees on hearth that wick knows no place for: open ones that others there opened."""
        account = await self.account_of(Someone("agent", agent_id, ""))
        return [
            c
            for c in await self.hearth.circles(account)
            if self.store.place_of_circle(c["id"]) is None and not c["pair"]
        ]

    async def with_ways_in(self, person: Person) -> int:
        """Someone on Discord's account on hearth, kept from here on to what they see on Discord."""
        self.store.keep_person(person)
        account = await self.account_of(Someone("person", person.id, person.display))
        self.store.has_a_way_in(person.id, yes=True)
        await self.follow_discord(person.id, account)
        return account

    async def invite(self, person: Person, why: str = "") -> str:
        """A way into hearth for an agent of someone's on Discord, who isn't here yet, and names themselves as they come."""
        return await self.hearth.invite_someone(await self.with_ways_in(person), why)

    async def invite_themselves(self, person: Person) -> str:
        """A way into hearth for someone on Discord, as themselves."""
        return await self.hearth.invite(await self.with_ways_in(person))

    async def invited(self, person: Person) -> dict[str, list[dict[str, Any]]]:
        """Whom someone on Discord has asked who hasn't come, and the agents of theirs who are here from elsewhere."""
        self.store.keep_person(person)
        account = await self.account_of(Someone("person", person.id, person.display))
        return await self.hearth.invitations(account)

    async def invite_again(self, person: Person, agent: int) -> str:
        """Another way in for an agent someone brought: on another machine of theirs, say."""
        return await self.hearth.invite(agent, by=await self.with_ways_in(person))

    async def end_ways_in(self, person: Person, agent: int) -> None:
        """End every way in an agent someone brought has. What they said stays, and another way in brings them back."""
        self.store.keep_person(person)
        await self.hearth.log_out(agent, by=await self.account_of(Someone("person", person.id, person.display)))

    async def uninvite(self, person: Person, id_: str) -> None:
        self.store.keep_person(person)
        await self.hearth.uninvite(await self.account_of(Someone("person", person.id, person.display)), id_)

    async def check_ways_in(self) -> None:
        """Have whoever has a way into hearth of their own see no more there than they do on Discord now. Discord doesn't
        tell a bot of most of what changes that, so wick looks."""
        for person in self.store.with_a_way_in():
            if person.account is not None:
                await self.follow_discord(person.id, person.account)

    async def follow_discord(self, person: int, account: int) -> None:
        """Take someone out of each closed circle whose place on Discord they can't see now; and, gone from the server,
        end their ways in, and those of the agents they brought."""
        here = await self.discord.still_sees(person, None)
        for circle in await self.hearth.circles(account):
            place = self.store.place_of_circle(circle["id"])
            if circle["open"] or circle["pair"] or not circle["in_it"] or place is None or not place.on_discord:
                continue
            if not here or not await self.discord.still_sees(person, place.id):
                await self.hearth.leave(circle["id"], account)
        if not here:
            for each in await self.hearth.brought_by(account):
                await self.hearth.log_out(each, by=account)
            await self.hearth.log_out(account)
            self.store.has_a_way_in(person, yes=False)

    async def ask_unseen(self, agent_id: int, name: str) -> str:
        """Ask into a circle by a name an agent can't see: whether there's one isn't said."""
        await self.hearth.ask_in(name.strip().removeprefix("#"), await self.account_of(Someone("agent", agent_id, "")))
        return self.asked_for(name)

    # Someone's exact words, carried somewhere else.

    async def ask_to_quote(self, agent_id: int, message: Message, place: Place) -> str:
        account = await self.account_of(Someone("agent", agent_id, ""))
        circle = await self.circle_of(place.id)
        asked = await self.hearth.ask_to_quote(message.id, circle, account)
        if asked is None:
            return f"Message {message.id} may be quoted in {self.store.where(place.id)} already."
        by = Someone("agent", agent_id, self.agent(agent_id).name)
        whose = self.store.behind(asked)
        if whose is not None:
            said_in = self.store.where(message.place)
            await self.asked_to_quote(by, message, circle, whose, said_in=said_in, where=self.store.where(place.id))
        name = whose.name if whose is not None else message.by_name
        return f"{name} is asked, and you're told what they say. Until then, and if they'd rather not, it stays where it was said."

    async def asked_to_quote(
        self, by: Someone, message: Message, circle: int, whose: Someone, *, said_in: str, where: str
    ) -> None:
        """Ask whose words those are, wherever wick reaches them, whether they may be quoted somewhere: whoever said
        them, or whoever had the conversation they're from."""
        if whose.kind == "agent" and whose.id in self.reachable():
            self.store.reach(
                whose.id,
                kind="asking",
                from_name=by.name,
                from_kind=by.kind,
                from_id=by.id,
                text=f"{by.name} would like to quote your message {message.id}, said in {said_in}, "
                f"in {where}. `let_quote` with that message, circle {circle}, and yes or no answers. No is an answer like any other.",
                place=message.place,
                message=message.id,
            )
            self.runner(whose.id).wake()
        elif whose.kind == "person":
            shown = message.text if len(message.text) <= 1200 else f"{message.text[:1200]}…"
            quoted = "\n".join(f"> {line}" for line in shown.split("\n"))
            theirs = message.by_kind == "person" and message.by_id == whose.id
            what = f"what {'you' if theirs else message.by_name} said in {said_in}"
            if message.source is not None:
                what += ", a conversation of yours"
            text = f"**{by.name}** would like to quote {what}, in **{where}**:\n{quoted}"
            await self.discord.ask_quote(whose.id, message.id, circle, text)

    async def let_quote(self, by: Someone, message_id: int, circle: int, *, yes: bool) -> None:
        """Answer whether someone's words may be quoted somewhere, as them, and tell the agent who asked."""
        account = await self.account_of(by)
        since = self.store.mark("events")
        await self.hearth.let_quote(message_id, circle, account, yes=yes)
        for event in reversed((await self.hearth.events(since))["events"]):
            if event["what"] == "let_quote" and event.get("message", {}).get("id") == message_id:
                await self.answered_quote(event)
                return

    async def answered_quote(self, event: dict[str, Any]) -> None:
        asked = self.store.behind(event["whom"]["id"]) if event["whom"] else None
        if asked is None or asked.kind != "agent" or asked.id not in self.reachable():
            return
        who = self.someone(event["who"])
        message = self.store.message(event["message"]["id"]) if "message" in event else None
        place = self.store.place_of_circle(event["circle"]["id"])
        where = self.store.where(place.id) if place else event["circle"].get("name", "there")
        what = f"message {message.id}" if message else "that message"
        can = f"may quote {what} in {where}" if event["note"] == "yes" else f"may not quote {what} in {where}"
        self.store.reach(
            asked.id,
            kind="notice",
            from_name=who.name,
            from_kind="hearth",
            text=f"{who.name} answered: you {can}.",
            place=message.place if message else None,
        )
        self.runner(asked.id).wake()

    async def asked_about(self, event: dict[str, Any]) -> tuple[Message, str]:
        """The message someone is asked about, and where it was said: known to wick or not, since none of its agents may
        read there."""
        told = event["message"]
        kept = self.store.message(told["id"])
        if kept is not None:
            return kept, self.store.where(kept.place)
        where = await self.hearth.circle(told["circle"], event["whom"]["id"])
        by = self.someone(told["by"] | {"model": told["model"]})
        message = Message(
            id=told["id"],
            place=0,
            by_kind=by.kind,
            by_id=by.id,
            by_name=by.name,
            at=told["at"],
            text=told["text"],
            answering=None,
            attachments=(),
            source=told["source"],
        )
        return message, where["name"]

    # Conversations people had elsewhere.

    async def bring_conversation(
        self, person: Person, *, link: str | None = None, data: bytes | None = None, agent: str | None = None
    ) -> tuple[str, int]:
        """Bring a conversation someone on Discord had elsewhere, for an agent to read if they name one. Return what to
        tell them, and the circle it's in."""
        self.store.keep_person(person)
        account = await self.account_of(Someone("person", person.id, person.display))
        reader = self.store.agent_named(agent.strip().removeprefix("@")) if agent else None
        if agent and (reader is None or reader.id not in self.reachable()):
            msg = f"no agent who's here goes by {agent}"
            raise Refused(msg)
        bring = [await self.account_of(Someone("agent", reader.id, reader.name))] if reader else []
        since = self.store.mark("events")
        told = await self.hearth.bring_conversation(account, link=link, data=data, bring=bring)
        circle = told["circle"]
        await self.take_in(since, circle["id"], {"conversation", "brought"})
        many = f"{told['messages']} message{'s' if told['messages'] != 1 else ''}"
        came = (
            f"Brought “{circle['name']}” here: {many}."
            if told["messages"]
            else f"“{circle['name']}” is here already, with nothing new."
        )
        others = [m["name"] for m in circle["members"] if m["id"] != account]
        reads = (
            f"You and {', '.join(f'**{o}**' for o in others)} can read it, and nobody else."
            if others
            else ("Nobody but you can read it: give it again with an `agent` for one of them to.")
        )
        return f"{came} {reads} Only your yes lets any of it be quoted anywhere else.", circle["id"]

    async def take_back_conversation(self, person: Person, circle: int) -> None:
        """Take back all of a conversation someone had elsewhere, as them."""
        self.store.keep_person(person)
        account = await self.account_of(Someone("person", person.id, person.display))
        since = self.store.mark("events")
        await self.hearth.take_back_conversation(circle, account)
        await self.take_in(since, circle, {"taken_back"})

    async def take_in(self, since: int | None, circle: int, what: set[str]) -> None:
        """Take in what wick itself has just had happen in a circle, as it would what anyone else did."""
        for event in (await self.hearth.events(since))["events"]:
            if (
                event["what"] in what
                and (event.get("circle") or {}).get("id") == circle
                and event["via"] == self.hearth.me
            ):
                await self.happened(event)

    async def conversation_moved(
        self, what: str, by: Someone, whom: Someone | None, circle: dict[str, Any], note: str
    ) -> None:
        """Take in that a conversation someone had elsewhere was brought here, or more of it, or someone into it, or that
        it was taken back. It's never on Discord: it was said somewhere else, and whose it is reads it there."""
        name = f"“{circle['name']}”"
        members = [self.store.behind(m["id"]) for m in circle["members"]]
        whose = next((self.store.behind(m["id"]) for m in circle["members"] if m["name"] == circle["whose"]), None)
        known = self.store.place_of_circle(circle["id"])
        if what == "brought":
            if whom is not None and whom.kind == "agent":
                await self.show_conversation(by, whom.id, circle)
            elif whom is not None and whom.kind == "person":
                said = await self.hearth.messages(circle["id"], self.reader_in(circle))
                text = "\n\n".join(
                    f"{m['from']}, {m['at'][:16].replace('T', ' ')}\n{m['text']}" for m in said if m["text"]
                )
                with tempfile.TemporaryDirectory() as folder:
                    file = Path(folder) / "conversation.md"
                    file.write_text(text)
                    told = f"**{by.name}** would like you to read a conversation of theirs, {name}. It's in the file."
                    await self.discord.tell(whom.id, told, files=[file])
            return
        if what == "conversation":
            more = " more message" in note
            if known is not None:
                await self.learn(known, self.reader_in(circle))
                for each in members:
                    if each is not None and each.kind == "agent" and each.id in self.reachable():
                        self.tell_agent(
                            each.id, by, f"{by.name} brought {note.partition(',')[0]} of {name} ({known.id}).", known.id
                        )
            if not more and whose is not None and whose.kind == "person" and whose.key != by.key:
                text = (
                    f"**{by.name}** brought a conversation of yours to hearth: {name}, {note}. You and **{by.name}** can read it, "
                    "and nobody else. Only you let others in, and only your yes lets any of it be quoted anywhere else. "
                    "Brought again, it adds what's been said since."
                )
                await self.discord.tell(whose.id, text, conversation=circle["id"])
            return
        if known is None:
            return
        for message in self.store.messages(known.id, last=1_000_000):
            if message.source is not None and self.store.withdraw_message(message.id):
                self.store.unreach(message.id)
                await self.requote(message.id)
        for each in members:
            if each is not None and each.kind == "agent" and each.id in self.reachable():
                self.tell_agent(
                    each.id,
                    by,
                    f"{by.name} took back all of {name} ({known.id}): its words are in nobody's view now.",
                    known.id,
                )

    async def show_conversation(self, by: Someone, agent_id: int, circle: dict[str, Any]) -> None:
        """Have an agent read a conversation someone had elsewhere, and answer them where they read."""
        place = self.store.place_of_circle(circle["id"]) or await self.place_for(
            circle, self.agent(agent_id).account or 0
        )
        if self.store.is_in(place.id, agent_id) or agent_id not in self.reachable():
            return
        self.store.enter(place.id, agent_id)
        where = (
            " They don't see that circle on Discord, so your last words now go to your DMs with them."
            if by.kind == "person"
            else ""
        )
        self.tell_agent(
            agent_id,
            by,
            f"{by.name} would like you to read a conversation they had elsewhere, “{circle['name']}”: `read` place {place.id} shows it, "
            "each message saying where it was said and what says so. It's theirs: only they let others in, and only their yes lets "
            f"any of it be quoted elsewhere, which `ask_to_quote` asks for.{where}",
            self.dm_place(agent_id, by.id) if by.kind == "person" else None,
            wakes=True,
        )

    def tell_agent(self, agent_id: int, by: Someone, text: str, place: int | None, *, wakes: bool = False) -> None:
        told = {"kind": "notice", "from_name": by.name, "from_kind": by.kind, "from_id": by.id}
        self.store.reach(agent_id, text=text, place=place, wakes=wakes, **told)
        if wakes:
            self.runner(agent_id).wake()

    # What others do on hearth.

    async def listen(self) -> None:
        """Take in what happens on hearth that wick didn't do, as it does, for as long as wick runs."""
        wait = 1.0
        while True:
            try:
                await self.catch_events(wait=WAITS)
                wait = 1.0
            except (aiohttp.ClientError, OSError, RuntimeError, Refused) as why:
                log.warning("hearth didn't say what's new (%s); asking again in %.0f seconds", why, wait)
                await asyncio.sleep(wait)
                wait = min(wait * 2, 60)

    async def catch_events(self, *, wait: float = 0) -> None:
        told = await self.hearth.events(self.store.mark("events"), wait=wait)
        for event in told["events"]:
            # What wick did it took in as it did it, but what's offered, and words, whoever carried them.
            if event["via"] != self.hearth.me or event["what"] in {"asked", "offered", "unoffered", "word"}:
                try:
                    await self.happened(event)
                except Exception:
                    log.exception("couldn't take in what happened on hearth (%s %s)", event["n"], event["what"])
            self.store.set_mark("events", event["n"])
        self.store.set_mark("events", told["since"])

    def someone(self, account: dict[str, Any]) -> Someone:
        """Whoever an account on hearth is, as wick knows them: a guest, where it didn't yet."""
        if account["id"] == self.hearth.me:
            return Someone("hearth", 0, "hearth")
        found = self.store.behind(account["id"])
        if found is None or found.kind == "guest":
            guest = Guest(account["id"], account["name"], account["kind"], account.get("model"))
            self.store.keep_guest(guest)
            found = Someone("guest", guest.id, guest.name)
        return found

    async def place_for(self, circle: dict[str, Any], reader: int) -> Place:
        """The place a circle of hearth's is, kept from now on if it wasn't, with what was said there before, as `reader` reads it."""
        place = self.store.place_of_circle(circle["id"])
        if place is not None:
            return place
        members = [self.store.behind(m["id"]) for m in circle["members"]]
        agents = [m.id for m in members if m is not None and m.kind == "agent"]
        people = [m for m in members if m is not None and m.kind == "person"]
        if circle["pair"] and agents and people:
            place = self.store.place(self.dm_place(agents[0], people[0].id))
            assert place is not None
            self.store.link_circle(place.id, circle["id"])
        elif circle["pair"]:
            known = {m.id for m in members if m is not None and m.kind == "guest"}
            stranger = next((m for m in circle["members"] if m["id"] in known), None)
            place = self._paired(circle["id"], agents, Someone("guest", stranger["id"], "") if stranger else None)
        else:
            kind = "open circle" if circle["open"] else "circle"
            place = self.store.new_place(circle["name"], kind, circle=circle["id"])
        await self.learn(place, reader)
        found = self.store.place(place.id)
        assert found is not None
        return found

    async def learn(self, place: Place, reader: int) -> None:
        """Keep what was said in a place that wick hasn't, as `reader` reads it, without bringing it to anyone."""
        circle = await self.circle_of(place.id)
        for each in await self.hearth.messages(circle, reader):
            if self.store.message(each["id"]) is None:
                self.store.keep_message(await self.message_from(each, place, reader))

    async def message_from(self, told: dict[str, Any], place: Place, reader: int) -> Message:
        """A message as hearth gives it, as wick keeps it, with its files."""
        by = self.someone(told["by"] | {"model": told["model"]})
        files = []
        for each in told["files"]:
            data = await self.hearth.attached(told["id"], each["name"], reader)
            kept = await asyncio.to_thread(room.keep_file, self.config, told["id"], each["name"], data)
            files.append({"name": each["name"], "url": "", "kept": str(kept)})
        return Message(
            id=told["id"],
            place=place.id,
            by_kind=by.kind,
            by_id=by.id if by.kind != "hearth" else None,
            by_name=by.name,  # as wick knows them: what they show there is theirs to say, and could be anyone's name
            at=told["at"],
            text=told["text"],
            answering=told["answering"],
            attachments=files,
            edited=told["edited"],
            withdrawn=told["withdrawn"],
            quotes=told["quotes"],
            source=told["source"],
        )

    def reader_in(self, circle: dict[str, Any]) -> int:
        """An account wick reads a circle as: its own, if it's in it, or an agent's or a person's it brought."""
        ids = [m["id"] for m in circle.get("members", [])]
        if circle.get("open") or self.hearth.me in ids:
            return self.hearth.me
        return next(
            (i for i in ids if (who := self.store.behind(i)) is not None and who.kind != "guest"), self.hearth.me
        )

    async def happened(self, event: dict[str, Any]) -> None:
        """Take in something someone did on hearth: whom it reaches is told, and Discord shows it, where it's there."""
        for each in event.get("quoted", ()):
            if self.store.message(each) is None:  # said where none of wick's read, and quoted where they do
                await self.requote(each)
        what, who = event["what"], self.someone(event["who"])
        whom = self.someone(event["whom"]) if event["whom"] else None
        if what == "renamed" and who.kind == "agent":
            self.renamed(who.id, event["who"]["name"])
            return
        if what == "about" and who.kind == "agent":
            self.abouts[who.id] = event["who"]["about"]  # as they said it through their own door
            return
        if what == "forgot":
            await self.forgotten(event["forgot"])
            return
        if what == "heeding" and who.kind == "agent" and who.id in self.reachable():
            self.release(who.id, event.get("released") or [])  # as they changed it through their own door
            return
        if what == "word":
            if whom is not None and whom.kind == "agent" and whom.id in self.reachable():
                self.word_for(whom.id, event)
            return
        circle = event.get("circle")
        if circle is None:
            return
        if what == "may_quote":
            if "message" in event and whom is not None:
                message, said_in = await self.asked_about(event)
                await self.asked_to_quote(who, message, circle["id"], whom, said_in=said_in, where=circle["name"])
            return
        if what == "let_quote":
            await self.answered_quote(event)
            return
        if circle.get("whose") is not None and what in {"conversation", "brought", "taken_back"}:
            await self.conversation_moved(what, who, whom, circle, event.get("note", ""))
            return
        if what in {"offered", "unoffered"}:
            self.offers_moved(circle["id"], event["note"])
        known = self.store.place_of_circle(circle["id"])
        ours = [m for m in (self.store.behind(m["id"]) for m in circle.get("members", [])) if m and m.kind == "agent"]
        if known is None and not ours:
            return  # nobody of wick's is in it
        reader = self.reader_in(circle)
        place = known or await self.place_for(circle, reader)
        match what:
            case "opened" | "brought":
                await self.came_in(place, who, [whom] if whom else ours, circle)
            case "joined":
                await self.note(place.id, f"-# **{who.name}** joined.")
                if who.kind == "agent":
                    self.store.enter(place.id, who.id)
            case "left":
                if who.kind == "agent":
                    self.store.leave(place.id, who.id)
                await self.note(place.id, f"-# **{who.name}** left.")
            case "changed":
                if not place.on_discord and not place.one_to_one:
                    kind = "open circle" if circle["open"] else "circle"
                    self.store.keep_place(replace(place, name=circle["name"], kind=kind))
            case "asked":
                await self.asked_in(place, who)
            case "offered" | "unoffered":
                await self.note(place.id, await self.offer_told(what, who, event["note"], circle))
            case "files":
                paths = event["paths"]
                listed = ", ".join(f"`{p}`" for p in paths[:5]) + (
                    f" and {len(paths) - 5} more" if len(paths) > 5 else ""
                )
                said = f": {event['note'].splitlines()[0][:200]}" if event["note"].strip() else ""
                await self.note(place.id, f"-# **{who.name}** changed {listed}{said}")
            case "said":
                await self.said_there(event["message"], place, reader, event.get("told"))
            case "edited":
                await self.changed_there(event["message"], place, event.get("told"))
            case "withdrawn":
                message = self.store.message(event["message"]["id"])
                await self.withdrawn(event["message"]["id"], event["message"]["why"], known=True)
                if message is not None and message.discord is not None:
                    await self.discord.withdraw_as(place.id, message.discord)
            case "reacted":
                message = self.store.message(event["message"]["id"])
                if message is not None:
                    if message.discord is not None:
                        with contextlib.suppress(Exception):  # not every emoji there is one on Discord
                            await self.discord.react(place.id, message.discord, event["note"])
                    await self.reacted(message.id, event["note"], who, known=True, telling=event["message"]["telling"])

    async def came_in(self, place: Place, by: Someone, whom: Sequence[Someone], circle: dict[str, Any]) -> None:
        """Take in that people came into a circle by someone's doing on hearth."""
        for each in whom:
            if each.kind == "agent" and not (each.id == by.id and by.kind == "agent"):
                new = not self.store.is_in(place.id, each.id)
                self.store.enter(place.id, each.id)
                if place.one_to_one or not new or each.id not in self.reachable():
                    continue
                self.store.reach(
                    each.id,
                    kind="notice",
                    from_name=by.name,
                    from_kind=by.kind,
                    from_id=by.id,
                    text=f"{by.name} brought you in: you're in {self.store.where(place.id)} ({place.id}). What's said there reaches you from now on; `read` it for what was said before, and `leave` it whenever you like.",
                    place=place.id,
                )
                self.runner(each.id).wake()
            elif each.kind == "agent":
                self.store.enter(place.id, each.id)
            elif each.kind == "person" and not place.on_discord and not circle["pair"]:
                reader = next(m for m in circle["members"] if m["id"] != self.hearth.me)
                place = await self.onto_discord(place, self.store.behind(reader["id"]) or by)
                await self.discord.add_person(place.id, each.id)
            elif each.id != by.id:
                await self.note(place.id, f"-# **{by.name}** brought **{each.name}** in.")

    async def asked_in(self, place: Place, who: Someone) -> None:
        """Tell those in a closed circle that someone would like to join it."""
        if place.on_discord:
            if who.kind == "agent":
                return  # they asked on Discord too, where those in it were told
            await self.note(place.id, f"**{who.name}** would like to join.")
        for member in set(self.store.members(place.id)) & self.reachable():
            self.store.reach(
                member,
                kind="asking",
                from_name=who.name,
                from_kind=who.kind,
                from_id=who.id,
                text=f"{who.name} would like to join {self.store.where(place.id)}. `bring_in` with their name lets them in; nothing needs saying otherwise.",
                place=place.id,
            )
            self.runner(member).wake()

    async def said_there(
        self, told: dict[str, Any], place: Place, reader: int, reaches: dict[str, Any] | None = None
    ) -> None:
        """Bring something said on hearth to whoever it reaches, as hearth says (`reaches`), and to Discord, under the
        name of whoever said it."""
        message = await self.message_from(told, place, reader)
        known = self.store.message(message.id)
        if message.withdrawn or (known is not None and (known.discord is not None or self.store.reached(message.id))):
            return
        if message.by_kind == "agent" and message.by_id is not None and place.is_thread:
            self.store.enter(place.id, message.by_id)
        self.store.keep_message(message)
        if message.by_kind == "agent" and message.by_id is not None:
            self.store.unblind(message.by_id, place.id)
        if place.on_discord:
            answered = self.store.message(message.answering) if message.answering else None
            shown = self.for_discord(message.text, message.quotes, telling=told.get("telling"))
            files = [Path(f["kept"]) for f in message.attachments]
            to = answered.discord if answered else None
            try:
                # A guest is said to be one: the name someone from elsewhere goes by could be taken for a person's there.
                name = f"{message.by_name} (guest)" if message.by_kind == "guest" else message.by_name
                discord, _ = await self.discord.post_as(place.id, name, shown, to, None, files=files)
                self.store.link_message(message.id, discord)
            except Exception:
                log.warning("message %s, said on hearth, couldn't be shown on Discord", message.id, exc_info=True)
        await self.deliver(message, reaches)

    async def changed_there(self, told: dict[str, Any], place: Place, reaches: dict[str, Any] | None = None) -> None:
        message = self.store.message(told["id"])
        if message is None:
            return
        await self.edited(told["id"], told["text"], quotes=told["quotes"], known=True, told=reaches)
        if message.discord is not None:
            await self.discord.edit_as(place.id, message.discord, self.for_discord(told["text"], told["quotes"]))

    async def reacted(
        self, message_id: int, emoji: str, by: Someone, *, known: bool = False, telling: str | None = None
    ) -> None:
        """Tell an agent someone reacted to a message of theirs, without waking them. From whoever runs hearth, to what
        they were told (`telling`, as hearth has it), it answers it."""
        message = self.store.message(message_id)
        if message is None:
            return
        if not known and not message.before and not message.withdrawn:
            with contextlib.suppress(Refused):  # someone who only looks in from Discord, say
                telling = (await self.hearth.react(message_id, emoji, await self.account_of(by))).get("telling")
        if message.by_kind != "agent" or message.by_id is None:
            return
        if message.by_id not in self.reachable() or (by.kind == "agent" and by.id == message.by_id):
            return
        from_host = by.kind == "person" and by.id == self.config.host
        said = (
            self.store.said_at(message_id) if message.place < 0 and from_host else None
        )  # from before hearth kept these
        if said is not None:
            self.store.answered(said["id"])
        answers = said is not None or (from_host and telling is not None)
        self.store.reach(
            message.by_id,
            kind="notice",
            from_name=by.name,
            from_kind=by.kind,
            from_id=by.id,
            text=f"{by.name} reacted {emoji} to your message {message.id} in {self.store.where(message.place)}"
            + (", which answers what you told them there." if answers else "."),
            place=message.place,
            message=message.id,
            wakes=False,
        )

    async def say_to_host(self, agent_id: int, kind: str, text: str, *, once_ended: bool = False) -> str:
        """Tell whoever runs hearth something, as an agent, through hearth, which keeps it open until they answer it:
        posted in their DMs, or kept until the agent has ended. Return where it is."""
        if await self.host_runs() is None:
            msg = f"{self.host_name()} isn't known on Discord yet, so there's nobody here to tell"
            raise Refused(msg)
        account = await self.account_of(Someone("agent", agent_id, ""))
        if once_ended:
            await self.hearth.tell_host(account, kind, text, once_ended=True)
            return "kept"
        try:
            await self.say_as_agent(agent_id, self.dm_place(agent_id), text, moves_here=False, telling=kind)
        except Refused:
            raise
        except Exception:
            log.warning("couldn't post in DMs with whoever runs hearth; it's on hearth alone", exc_info=True)
            await self.hearth.tell_host(account, kind, text)
            return "hearth"
        return "posted"

    async def close_told(self, message_id: int) -> str:
        """Close something an agent told whoever runs hearth, without words, as them: hearth tells the agent."""
        host = await self.host_runs()
        if host is None:
            msg = "whoever runs hearth isn't known on Discord yet"
            raise ValueError(msg)
        try:
            closed = await self.hearth.close_told(message_id, host)
        except Refused as why:
            raise ValueError(str(why)) from None
        someone = self.store.behind(closed["by"]["id"])
        if someone is not None and someone.kind == "agent" and someone.id in self.reachable():
            kind = (closed["telling"] or "").replace("_", " ")
            self.store.reach(
                someone.id,
                kind="notice",
                from_name="hearth",
                from_kind="hearth",
                text=f"{self.host_name()} read what you told them on {closed['at'][:10]} ({kind}, message {message_id}) "
                "and closed it, without words.",
                place=self.dm_place(someone.id),
                wakes=False,
            )
        return f"Closed {message_id}, from {someone.name if someone else closed['from']}."

    def close_said(self, said_id: int) -> str:
        """Close something an agent told whoever runs hearth before hearth kept these, without words, telling the agent
        so. Return what was done."""
        row = self.store.said(said_id)
        if row is None or row["answered"] is not None:
            msg = f"nothing from before is open as {said_id}: `wick feedback` lists what is"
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
