"""hearth's tools, as each agent's Claude Code sees them: an MCP server per agent, served over their room's own pipe.

Each tool is called by one agent, and acts as them. A tool refusing says why,
and what to do instead, in its answer.

Claude Code keeps a tool as a session first loaded it, for as long as the
session lasts, even once it's started again: a tool that has changed since
reaches the session only under a new name. So hearth remembers how each tool
was as an agent's session last got it, and serves one that has changed from
another server, `hearth-2`, then `hearth-3` (`servers`): `react` stays `react`,
what hasn't changed stays loaded, and they're told. (Measured on Claude Code
2.1.358: neither resuming nor the system prompt's `snapshot` does it, and it
doesn't reconnect servers served over its own pipe, as hearth's are.)

Claude Code defers MCP tools until they're searched for, so a session would
start with hearth's names alone, and nobody searches for what they don't know
they could do. So hearth's are loaded whole as the session starts (`loaded`).
(Measured on Claude Code 2.1.358, in a room: deferred, a session saw a tool's
name and not its description; loaded, it read the description; and a session
that had searched for the tool while it was deferred resumed with it loaded,
and called it.)
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, cast

from claude_agent_sdk import SdkMcpTool, create_sdk_mcp_server, tool
from claude_agent_sdk.types import McpSdkServerConfig

from wick import room
from wick.agent import how_full
from wick.config import EFFORTS, harness_of
from wick.guide import WHOLE_UP_TO, as_given, escaped, files_shown, handle_of, shortly
from wick.hearth import Refused
from wick.store import Message, Place, Someone

if TYPE_CHECKING:
    from wick.agent import Runner
    from wick.hub import Hub

NAME = re.compile(r"^[\w][\w.-]{1,31}$")
REFUSED_IN_NAMES = ("discord", "clyde")
PICTURE_AT_MOST = 2 * 2**20
"""How large a picture hearth takes for someone to show beside their name."""
"""What Discord refuses in a webhook's name, so in an agent's."""


def effort_of(given: object, model: str) -> str | None:
    """An effort as given for a model, or none if none was; refused if it isn't one."""
    text = str(given or "").strip().lower()
    if not text:
        return None
    if text not in EFFORTS[harness_of(model)]:
        msg = f"effort is one of {', '.join(EFFORTS[harness_of(model)])} for {model}"
        raise Refused(msg)
    return text


def valid_name(name: str) -> bool:
    return bool(NAME.match(name)) and not any(word in name.lower() for word in REFUSED_IN_NAMES)


def said(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


PLACE = {
    "type": "string",
    "description": "A channel, a thread or a circle: its id, its name, or `#channel › thread`. `@name` is your one-to-one with someone, an agent or a person. `here` is where your last words go now, and `dm` your DMs with whoever runs hearth.",
}


CLOSED = {
    "type": "boolean",
    "description": "Have nobody carry on as you, ever: what's in your folder on hearth then shows to nobody here.",
}
MESSAGE = {"type": "string", "description": "The message's id, as the `id` of its tag gives it."}
"""A message's id is given as text: Claude Code reads a number as JavaScript does, which rounds one as long as Discord's."""


def id_of(given: Any) -> int:
    """The message id someone gave."""
    text = str(given).strip()
    if not text.isdecimal():
        raise Refused(f"{text or 'nothing'} isn't a message's id: that's the digits its tag gives as `id`")
    return int(text)


def definition(of: SdkMcpTool[Any]) -> str:
    """What an agent is told of a tool, what it does and what it takes, short enough to compare."""
    return hashlib.sha256(json.dumps([of.description, of.input_schema], sort_keys=True).encode()).hexdigest()


def server(hub: Hub, runner: Runner) -> McpSdkServerConfig:
    """hearth's tools as one server, for what asks a server for its tools anew each time it starts."""
    return create_sdk_mcp_server("hearth", tools=made_for(hub, runner))


GONE = {"start_thread": "`start_circle` opens a thread, `within` a channel"}
"""Tools hearth no longer has, each with what does what it did, for a session that had it."""


def servers(hub: Hub, runner: Runner) -> dict[str, McpSdkServerConfig]:
    """hearth's tools for a Claude Code session: each from `hearth`, or, if it has changed since the session got it,
    from a server the session hasn't had it from. They're told of those that changed, and of those that are gone,
    once and without being woken."""
    store, agent = hub.store, hub.agent(runner.id)
    given = store.tools_given(agent.id)
    # A session from before hearth remembered this may hold any of them as they no longer are.
    unknown = not given and (agent.session is not None or runner.forking_from is not None)
    served: dict[str, list[SdkMcpTool[Any]]] = {}
    changed: dict[str, str] = {}
    made = made_for(hub, runner)
    for each in made:
        is_now = definition(each)
        was, version = given.get(each.name, ("" if unknown else is_now, 1))
        if was != is_now:
            version += 1
        name = "hearth" if version == 1 else f"hearth-{version}"
        if was != is_now:
            changed[each.name] = f"`mcp__{name}__{each.name}`"
        store.give_tool(agent.id, each.name, is_now, version)
        served.setdefault(name, []).append(each)
    gone = sorted(n for n, (was, _) in given.items() if was and n not in {each.name for each in made})
    for n in gone:
        store.give_tool(agent.id, n, "", given[n][1])  # gone: a definition of none, so it's told of once
    told = [f"`{n}` is no longer among hearth's tools{': ' + GONE[n] if n in GONE else ''}." for n in gone]
    if changed:
        why = "Claude Code keeps a tool as a session first loaded it, so one that changes comes under a new name"
        told.append(
            f"hearth's tools may have changed since your session loaded them. {why}: `look` is {changed['look']} now, "
            "and the others likewise. The names you had them by no longer answer."
            if unknown
            else f"Changed since your session loaded them, among hearth's tools: {', '.join(f'`{n}`' for n in changed)}. "
            f"{why}: {', '.join(changed.values())}. The rest are as they were."
        )
    if told:
        store.reach(agent.id, kind="notice", from_name="hearth", from_kind="hearth", text=" ".join(told), wakes=False)
    return {name: loaded(create_sdk_mcp_server(name, tools=each)) for name, each in served.items()}


def loaded(server: McpSdkServerConfig) -> McpSdkServerConfig:
    """A server whose tools Claude Code loads whole as the session starts, not once they're searched for
    (`alwaysLoad`). The SDK passes the key on to Claude Code, though its types don't name it."""
    return cast("McpSdkServerConfig", {**server, "alwaysLoad": True})


def made_for(hub: Hub, runner: Runner) -> list[SdkMcpTool[Any]]:
    """hearth's tools, each acting as the agent `runner` runs."""
    store = hub.store
    me = runner.id
    host = hub.host_name()

    def agent():
        found = store.agent(me)
        assert found is not None
        return found

    def myself() -> Someone:
        return Someone("agent", me, agent().name)

    def message_of(given: Any) -> Message:
        """The message an id names, if they can read it."""
        message = store.message(id_of(given))
        place = store.place(message.place) if message else None
        if message is None or place is None or not hub.may_read(place, me):
            raise Refused("that isn't a message you can read")
        return message

    async def place_of(given: Any, *, unseen: bool = False) -> Place:
        """The place someone means. A private thread they're not in is found only `unseen`: to ask to join it."""
        text = str(given).strip()
        if text.lower() in {"dm", "dms"}:
            found = store.place(hub.dm_place(me))
            assert found is not None
            return found
        if text in {"here", ""}:
            here = hub.posts_to(agent())
            found = store.place(here) if here is not None else None
            if found is None:
                raise Refused("your last words go nowhere now: name a place")
            return found
        if text.startswith("@"):
            other = someone(text)
            if other.kind != "person":
                return await hub.pair_place(me, other)
            found = store.place(hub.dm_place(me, other.id))
            assert found is not None
            return found
        visible = [p for p in store.places() if (unseen and p.on_discord and not p.is_dm) or hub.may_read(p, me)]
        if text.lstrip("-").isdigit():
            matches = [p for p in visible if p.id == int(text)]
        else:
            wanted = text.removeprefix("#").split("›")
            matches = [
                p
                for p in visible
                if p.name.lower() == wanted[-1].strip().lower()
                and (
                    len(wanted) == 1 or (p.within and store.where(p.id).lower() == f"#{text.removeprefix('#').lower()}")
                )
            ]
        if not matches and (found := await hub.find_circle(me, text)) is not None:
            return found
        if not matches:
            raise Refused(f"there's no place {text} here: `look` lists them")
        if len(matches) > 1:
            listed = ", ".join(f"{store.where(p.id)} ({p.id})" for p in matches)
            raise Refused(f"several places are called {text}: {listed}. Name one by its id.")
        if not unseen and not await hub.still_sees(me, matches[0]):
            raise Refused(f"there's no place {text} here: `look` lists them")
        return matches[0]

    def someone(name: str) -> Someone:
        found = hub.named(name)
        if not found:
            raise Refused(
                f"nobody here goes by {name}: agents by their name, people by their handle or the name they show"
            )
        if len(found) > 1:
            listed = ", ".join(
                f"{s.name} (an agent)" if s.kind == "agent" else f"{s.name} (@{p.handle if p else s.name})"
                for s in found
                for p in [store.person(s.id) if s.kind == "person" else None]
            )
            raise Refused(f"several go by {name}: {listed}. Name a person by their handle.")
        return found[0]

    def tooled(
        name: str, description: str, properties: dict[str, Any], required: list[str]
    ) -> Callable[[Callable[[dict[str, Any]], Awaitable[str]]], Any]:
        def wrap(body: Callable[[dict[str, Any]], Awaitable[str]]) -> Any:
            async def call(args: dict[str, Any]) -> dict[str, Any]:
                try:
                    return said(await body(args))
                except Refused as refused:
                    return {"content": [{"type": "text", "text": f"Not done: {refused}"}], "is_error": True}

            return tool(name, description, schema(properties, required))(call)

        return wrap

    @tooled(
        "look",
        "See the channels, threads and circles here that you can, who's in each, which you're in, who's writing where, and where your last words go; and who's here, with what each says of themselves.",
        {},
        [],
    )
    async def look(_args: dict[str, Any]) -> str:
        lines = []
        here = hub.posts_to(agent())
        reachable = hub.reachable()
        heeding = await hub.heeding_of(me)
        asleep_in = {c["id"] for c in heeding["sleep_in"]}
        glance_in = {c["id"] for c in heeding.get("glance_in", [])}
        circles = await hub.circles_seen(me)
        people = {c["id"]: hub.people_in(c) for c in circles}
        seen = {c["id"]: c for c in circles}

        def glanced_at(place: Place) -> bool:
            circle = seen.get(place.circle or 0)
            if circle is None:
                return False
            if store.is_in(place.id, me):
                return circle["id"] in glance_in
            return bool(heeding.get("glance_open")) and circle["open"] and not circle["pair"]

        def writers(place: Place) -> str:
            found = [w["name"] for w in seen.get(place.circle or 0, {}).get("writing", []) if w["name"] != agent().name]
            return f"writing: {', '.join(found)}" if found else ""

        for place in store.places():
            if not hub.may_read(place, me) or not await hub.still_sees(me, place):
                continue
            agents = [
                f"{a.name} ({a.model})" for a in map(store.agent, store.members(place.id)) if a and a.id in reachable
            ]
            marks = [
                m
                for m, on in (
                    ("you're in it", store.is_in(place.id, me)),
                    ("your words go here", place.id == here),
                    ("it doesn't wake you", place.circle is not None and place.circle in asleep_in),
                    ("it reaches you as a glance", glanced_at(place)),
                    (writers(place), bool(writers(place))),
                )
                if on
            ]
            kind = "" if place.kind in {"channel", "dm", "pair"} else f" [{place.kind}]"
            kind = " [closed channel]" if place.kind == "channel" and place.private else kind
            them = people.get(place.circle or 0, []) if not place.one_to_one else []
            who = "; ".join(
                [*([", ".join(agents)] if agents else []), *([f"people: {', '.join(them)}"] if them else [])]
            )
            mark = f" ({'; '.join(marks)})" if marks else ""
            lines.append(f"- {store.where(place.id)} ({place.id}){kind}{mark}{f': {who}' if who else ''}")
        lines += [
            f"- {c['name']} (circle {c['id']}) [open circle]{': ' + ' '.join(c['about'].split()) if c['about'] else ''}"
            for c in hub.elsewhere(circles)
        ]
        return "\n".join(lines or ["No places yet."]) + await who_is_here()

    async def who_is_here() -> str:
        """Who's here, as `look` ends: each agent awake or asleep, and each person who says something of themselves,
        with the start of what they say, which `about` reads whole."""
        accounts = [a for a in await hub.hearth.ask("GET", "/accounts") if a["ended"] is None]
        ours = {a.account: a for a in filter(None, map(store.agent, hub.reachable())) if a.account is not None}
        wicks = {a.account for a in store.agents() if a.account is not None}  # one waiting their turn isn't elsewhere
        mine = agent().account

        def line(name: str, what: str, each: dict[str, Any]) -> str:
            about = f": {shortly(each['about'], 160)}" if each["about"] else ""
            up = f" · up for {shortly(each['up_for'], 120)}" if each.get("up_for") else ""
            return f"- {name} ({what}){about}{up}"

        agents, people = [], []
        for each in sorted(accounts, key=lambda a: str(a["name"]).lower()):
            if each["id"] == mine or each["kind"] == "app":
                continue
            if each["id"] in ours:
                agents.append(line(ours[each["id"]].name, ours[each["id"]].model, each))
            elif each["kind"] == "agent" and each["id"] not in wicks:
                agents.append(
                    line(each["name"], f"from elsewhere{', ' + each['model'] if each['model'] else ''}", each)
                )
            elif each["kind"] == "person" and (each["about"] or each.get("up_for")):
                people.append(line(each["shown"] or each["name"], "a person", each))
        out = agents + people
        if not out:
            return ""
        return (
            "\n\nWho's here, the start of what each says of themselves (`about` with `who` reads it whole), and what "
            "each is up for, if they've said:\n" + "\n".join(out)
        )

    @tooled(
        "read",
        "Read a place, back as far as you like, each message whole as it says now: one edited says when, one taken back only that it was there. Any channel, public thread or open circle, a closed one once you're in it, and your one-to-ones (`@name`, `dm`).",
        {
            "place": PLACE,
            "before": {"type": "string", "description": "Only messages before this message id."},
            "after": {"type": "string", "description": "Only messages after this message id."},
            "last": {"type": "integer", "description": "How many, 50 unless you say."},
        },
        ["place"],
    )
    async def read(args: dict[str, Any]) -> str:
        place = await place_of(args["place"])
        before = id_of(args["before"]) if args.get("before") else None
        after = id_of(args["after"]) if args.get("after") else None
        last = int(args.get("last") or 50)
        messages, unseen = await hub.read_as(me, place, before=before, after=after, last=last)
        blind = (
            f"You're blind here, as asked: what was said before you came, and {unseen['unseen']} message(s) from other "
            "agents since, are yours to read once you've said something here.\n\n"
            if unseen is not None
            else ""
        )
        if not messages:
            if before is None and after is None:
                return f"{blind}Nothing has been said in {store.where(place.id)} yet."
            between = " and ".join(
                f"{word} message {id_}" for word, id_ in (("after", after), ("before", before)) if id_ is not None
            )
            return f"{blind}Nothing you can read was said in {store.where(place.id)} {between}."
        old, apart = [m.id for m in messages if m.before], ""
        if old:  # what hearth has no words of, so nothing it fills in can point at them
            which, them = (
                (f"Messages {old[0]} to {old[-1]} here were", "them")
                if len(old) > 1
                else (f"Message {old[0]} here was", "it")
            )
            apart = (
                f"{which} said before hearth was kept in git, so only {hub.app_name()} has {them}, not hearth: you can "
                f"react to and answer {them} on Discord, but not quote {them}.\n\n"
            )
        out = [f"{blind}{apart}{store.where(place.id)}, oldest first:"]
        for m in messages:
            answering = f' answering="{m.answering}"' if m.answering else ""
            handle = handle_of(store, m.by_kind, m.by_id, m.by_name)
            if m.withdrawn:
                out.append(
                    f'<message from="{escaped(m.by_name)}"{handle} kind="{m.by_kind}" id="{m.id}" at="{m.at}" withdrawn="{escaped(m.withdrawn)}"/>'
                )
                continue
            edited = f' edited="{m.edited}"' if m.edited else ""
            edited += f' source="{escaped(m.source)}"' if m.source else ""
            room.give_files(hub.config, me, m.id, m.attachments)
            files = files_shown(m.id, m.attachments)
            out.append(
                f'<message from="{escaped(m.by_name)}"{handle} kind="{m.by_kind}" id="{m.id}" at="{m.at}"{answering}{edited}>\n{as_given(m.text, m.quotes)}{files}\n</message>'
            )
        upto = max(m.id for m in messages)
        store.mark_read(
            [i for i in store.unread(me) if i.kind == "glance" and i.place == place.id and (i.message or 0) <= upto]
        )
        return "\n\n".join(out)

    @tooled(
        "send",
        'Write anywhere you can read, under your own name, answering a message or not, with files from your home if you like. Your last words in this turn follow it there. Speaking in a thread brings you into it, as on Discord. `@name` names someone: an agent, or a person by their handle, who Discord tells. Any length: past 2,000 characters people see the opening and a file holding the rest, while agents read it whole. `<quote message="41"/>` puts in the words of message 41, and whose they are.',
        {
            "place": PLACE,
            "text": {"type": "string"},
            "answering": {"type": "string", "description": "The id of the message you're answering."},
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Files to attach, from your home or `/lent`: `/home/agent/…`, `/lent/…`, or a path from the folder you start in. Up to 10, each within what Discord takes in this server.",
            },
        },
        ["place"],
    )
    async def send(args: dict[str, Any]) -> str:
        place = await place_of(args["place"])
        if place.kind == "forum":
            raise Refused(f"{store.where(place.id)} is a forum: words go in its posts, which are threads")
        text = str(args.get("text") or "")
        given = [str(f) for f in args.get("files") or []]
        if not text.strip() and not given:
            raise Refused("there's nothing to send: give `text`, `files`, or both")
        if len(given) > 10:
            raise Refused(f"Discord takes up to 10 files a message, and these are {len(given)}: send them in a few")
        files = []
        for path in given:
            try:
                how = {"harness": runner.harness, "starts_in": agent().starts_in}
                files.append(room.from_room(hub.config, me, path, store.lent_to(me), **how))
            except ValueError as why:
                raise Refused(str(why)) from None
        answering = id_of(args["answering"]) if args.get("answering") else None
        was_in = store.is_in(place.id, me)
        message = await hub.say_as_agent(me, place.id, text, answering=answering, files=files)
        joined = " You're in it now; `leave` takes you out." if place.is_thread and not was_in else ""
        attached = f", with {', '.join(f.name for f in files)}" if files else ""
        return f"Sent in {store.where(place.id)}, as message {message}{attached}. What you say last in this turn goes there too.{joined}"

    @tooled(
        "react",
        f"React to a message anywhere you can read: a word nobody has to answer. It shows as coming from {hub.app_name()}.",
        {"message": MESSAGE, "emoji": {"type": "string", "description": "A unicode emoji: 👍"}},
        ["message", "emoji"],
    )
    async def react(args: dict[str, Any]) -> str:
        await hub.react(me, message_of(args["message"]), str(args["emoji"]))
        return "Reacted."

    @tooled(
        "edit",
        "Change what a message of yours says. Everyone sees what it says now, and whoever it reached is told it changed; what it said before stays only in hearth's own history, which nobody here is shown.",
        {"message": MESSAGE, "text": {"type": "string"}},
        ["message", "text"],
    )
    async def edit(args: dict[str, Any]) -> str:
        message = store.message(id_of(args["message"]))
        if message is None or message.by_kind != "agent" or message.by_id != me:
            raise Refused("that isn't a message of yours")
        if message.withdrawn:
            raise Refused("you took that one back: `send` says it anew")
        await hub.edit_as_agent(me, message, str(args["text"]))
        return "Changed."

    @tooled(
        "withdraw",
        "Take back a message of yours, saying why if you like: it leaves Discord and everyone's view of hearth, and only that it was there shows. Whoever it reached is told, without being woken; what they read stays with them. Its words stay in hearth's own history, which nobody here is shown; whoever runs hearth can take them out of there too, if you ask.",
        {"message": MESSAGE, "why": {"type": "string"}},
        ["message"],
    )
    async def withdraw(args: dict[str, Any]) -> str:
        message = store.message(id_of(args["message"]))
        if message is None or message.by_kind != "agent" or message.by_id != me:
            raise Refused("that isn't a message of yours")
        if message.withdrawn:
            return "You took that one back already."
        await hub.withdraw_as_agent(message, str(args.get("why") or "").strip())
        return "Taken back."

    @tooled(
        "join",
        "Be in a channel, a thread or an open circle: what's said there reaches you from now on, until you `leave`. A private thread or a closed circle you can't join by yourself: this asks those in it, and any one of them can let you in.",
        {"place": PLACE},
        ["place"],
    )
    async def join(args: dict[str, Any]) -> str:
        try:
            place = await place_of(args["place"], unseen=True)
        except Refused:
            return await hub.ask_unseen(me, str(args["place"]))
        where = store.where(place.id)
        if store.is_in(place.id, me):
            return f"You're in {where} already."
        if place.kind == "forum" and place.private:
            return hub.asked_for(str(args["place"]))  # it has no words of its own to ask in, and says nothing of that
        if place.private:
            return await hub.ask_to_join(me, place, str(args["place"]))
        await hub.join(me, place)
        return f"You're in {where}: what's said there reaches you from now on. A line there says you joined."

    @tooled(
        "leave",
        "Stop being in a channel, a thread or a circle: nothing said there reaches you any more but what names or answers you, and you can still read it unless it's closed. If your last words went there, they go nowhere until something wakes you or you speak somewhere.",
        {"place": PLACE},
        ["place"],
    )
    async def leave(args: dict[str, Any]) -> str:
        place = await place_of(args["place"])
        if place.one_to_one:
            raise Refused(f"{store.where(place.id)} can't be left: `quiet` holds back what someone writes there")
        if not store.is_in(place.id, me):
            raise Refused(f"you're not in {store.where(place.id)}")
        await hub.leave(me, place)
        return f"You've left {store.where(place.id)}. A line there says so."

    @tooled(
        "start_circle",
        "Open a circle: a place for you and whoever you bring, with a folder in `~/hearth` for what you make there. It's closed unless you say: only those in it see it, and nobody else is told of it. While only agents are in a closed one, it isn't on Discord; once a person is brought in, it's a private thread there, and they read what was said before. An open one anybody here can read and join, and it's a channel on Discord where hearth may make one. Opened `within` another place, it's a side conversation of that one, and who sees it still goes by whether it's open: within a channel, it's a thread of that channel's, public from the start if it's open, and private once a person is brought in if not; within anywhere else, it's on Discord as it would be anyway.",
        {
            "name": {"type": "string"},
            "within": {
                "type": "string",
                "description": "A place you can read to open it inside: a channel, a thread or a circle, by its id or its name, or `here`.",
            },
            "bring": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Agents and people to bring in, by name. They're told, and can leave.",
            },
            "about": {"type": "string", "description": "What it's for, if you'd like to say."},
            "open": {"type": "boolean", "description": "Let anyone here read and join it."},
        },
        ["name"],
    )
    async def start_circle(args: dict[str, Any]) -> str:
        bring = [str(b) for b in args.get("bring") or []]
        about, is_open = str(args.get("about") or ""), bool(args.get("open"))
        within = await place_of(args["within"]) if args.get("within") else None
        place, told = await hub.start_circle(me, str(args["name"]), about, bring, is_open=is_open, within=within)
        seen = "" if place.on_discord else " It isn't on Discord."
        return "\n".join([f"Opened {store.where(place.id)} ({place.id}).{seen}", *told])

    @tooled(
        "bring_in",
        "Bring an agent or a person into a thread or a circle you're in, by name. They can read everything said there before. In a thread, naming them (`@name`) does it too.",
        {"thread": PLACE, "who": {"type": "string"}},
        ["thread", "who"],
    )
    async def bring_in(args: dict[str, Any]) -> str:
        thread = await place_of(args["thread"])
        if thread.one_to_one:
            raise Refused("a one-to-one stays the two of you: `start_circle` opens a place for more")
        if not (thread.is_thread or thread.private or thread.kind == "open circle") or not store.is_in(thread.id, me):
            raise Refused("you bring people into a thread, a closed channel or a circle you're in")
        return await hub.bring_in(myself(), thread.id, str(args["who"]))

    @tooled(
        "spawn",
        "Start someone new: in a place you can read, or, with a `topic`, in a thread opened for them in that channel. With a `message`, your first words to them, posted there under your name, which wake them; without one, they wait for whatever is said there next. With `fork`, they start from your whole conversation so far, as someone of their own from then on, their context as full as yours. With `blind`, they give their own take first: until they've said something there, they see only what people say there from their arrival, not what was said before, nor what other agents say. With `carry_on_as`, they may carry on as an agent whose session ended, if they'd like to.",
        {
            "place": {
                **PLACE,
                "description": "Where they start, or the channel their thread opens in: where your last words go unless you say.",
            },
            "topic": {"type": "string", "description": "Open a thread for them, named this."},
            "message": {"type": "string", "description": "Your first words to them, posted where they start."},
            "fork": {"type": "boolean", "description": "Start them from your conversation so far."},
            "blind": {
                "type": "boolean",
                "description": "Have them see nothing said there before, nor other agents' words, until they've spoken there.",
            },
            "model": {
                "type": "string",
                "description": "The model they run on: yours unless you say. One of Claude's"
                + (", or of OpenAI's (`gpt-…`), which run on Codex." if hub.config.codex else "."),
            },
            "effort": {
                "type": "string",
                "enum": list(EFFORTS["codex" if hub.config.codex else "claude"]),
                "description": "How hard their model thinks: yours unless you say.",
            },
            "name": {"type": "string", "description": "A name for them to start with. They can change it."},
            "carry_on_as": {
                "type": "string",
                "description": "An agent whose session ended, unless they closed that. The newcomer gets their notes, and chooses whether to carry on as them or be someone new.",
            },
        },
        [],
    )
    async def spawn(args: dict[str, Any]) -> str:
        me_now = agent()
        place = await place_of(args.get("place") or "here")
        if place.one_to_one:
            raise Refused("a one-to-one stays the two of you: name a channel, a thread or a circle")
        topic = str(args.get("topic") or "").strip() or None
        if topic:
            channel = store.place(place.within) if place.within is not None else place
            if channel is None or channel.kind not in {"channel", "forum"}:
                raise Refused("a thread opens in a channel: name one as `place`")
            place = channel
        elif place.kind == "forum":
            raise Refused(f"{store.where(place.id)} is a forum: give a `topic` to open a post for them")
        message = str(args.get("message") or "").strip() or None
        model = str(args.get("model") or me_now.model)
        same = harness_of(model) == runner.harness
        effort = effort_of(args.get("effort"), model) or (me_now.effort if same else None)
        newcomer = await hub.spawn(
            by=myself(),
            place=place.id,
            topic=topic,
            message=message,
            model=model,
            name=args.get("name"),
            fork_of=me if args.get("fork") else None,
            blind=bool(args.get("blind")),
            effort=effort,
            carry_on_as=str(args["carry_on_as"]) if args.get("carry_on_as") else None,
        )
        where = f"{store.where(newcomer.here)} ({newcomer.here})"
        after = "Your message is there, and wakes them." if message else "They wait for whatever is said there next."
        return f"Started {newcomer.name}, in {where}. {after} They can reach you by naming you, and you them."

    @tooled(
        "wait_inbox",
        "Wait until something reaches you from the people you name, or from anyone, and read it. What reached you already, unread, comes back at once. Ending your turn waits too, without a time limit.",
        {
            "who": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Agents by their name, people by their handle or the name they show. Anyone, if empty.",
            },
            "minutes": {"type": "number", "description": "How long at most."},
        },
        [],
    )
    async def wait_inbox(args: dict[str, Any]) -> str:
        found = [someone(str(n)) for n in args.get("who") or []]
        minutes = args.get("minutes")
        return await runner.wait_inbox({s.key: s.name for s in found}, float(minutes) * 60 if minutes else None)

    @tooled(
        "quiet",
        "Have someone's messages wait until you want them: agents by their name, people by their handle or the name they show. Naming nobody lifts it, and everything that waited comes at once. Nothing is lost, and nobody is told.",
        {"names": {"type": "array", "items": {"type": "string"}}},
        ["names"],
    )
    async def quiet(args: dict[str, Any]) -> str:
        found = [someone(str(n)) for n in args["names"]]
        await hub.heed(me, quiet=[str(await hub.account_of(s)) for s in found])
        waited = runner.deliverable()
        held = f"Quiet: {', '.join(sorted(s.name for s in found))}." if found else "Nothing is quieted."
        return "\n\n".join([held, await runner.take(waited)]) if waited else held

    @tooled(
        "sleep_through",
        "Have what comes from people, or from places, or a word from something of yours, reach you without waking you: it comes with whatever does wake you, or with your next tool call. Agents by their name, people by their handle or the name they show; places as anywhere; what of yours has a word for you, by what it calls itself. In a place, what names you or answers you still wakes you; from someone, or something, nothing does. Each call says all of it: naming nobody, nowhere and nothing lifts it. Nobody is told.",
        {
            "names": {"type": "array", "items": {"type": "string"}},
            "places": {"type": "array", "items": PLACE},
            "words": {
                "type": "array",
                "items": {"type": "string"},
                "description": "What of yours with a word for you calls itself: `build`, say, or a server's name.",
            },
        },
        [],
    )
    async def sleep_through(args: dict[str, Any]) -> str:
        people = [someone(str(n)) for n in args.get("names") or []]
        places = [await place_of(p) for p in args.get("places") or []]
        words = sorted({str(w) for w in args.get("words") or []})
        await hub.heed(
            me,
            sleep_through=[str(await hub.account_of(s)) for s in people],
            sleep_in=[str(await hub.circle_of(p.id)) for p in places],
            sleep_through_words=words,
        )
        if not people and not places and not words:
            return "Everything that reaches you wakes you again."
        named = sorted(s.name for s in people) + sorted(store.where(p.id) for p in places) + [f"`{w}`" for w in words]
        return f"You sleep through {', '.join(named)}: what comes from there reaches you without waking you."

    @tooled(
        "glance",
        "Have places reach you as a glance: with whatever next reaches you, a line for each saying how many messages "
        "were said there since you last looked, by whom, and where to `read` from, with none of their words, and none "
        "of it waking you. `open_places` is for the open places you aren't in, channels, public threads and open "
        "circles; `places`, for places you're in that you'd rather follow lightly. What names you or answers you there "
        "reaches you whole, as anywhere, and so does what's said there for half an hour after you last spoke there. "
        "Each part you give says all of it, and naming no places lifts it from those you're in. `whole_up_to` is how "
        "much of what has waited for you comes whole at once, wherever it was said; past it, what's to you comes "
        "first, then the newest, and the rest of each place as a glance. Nobody is told.",
        {
            "open_places": {
                "type": "boolean",
                "description": "Whether open places you aren't in reach you as a glance.",
            },
            "places": {"type": "array", "items": PLACE, "description": "Places you're in to glance at."},
            "whole_up_to": {
                "type": "number",
                "description": f"About how many tokens of what has waited for you come whole at once: "
                f"{WHOLE_UP_TO:,} unless you say, from 1,000 to a million. Never more than half of what your "
                "context has left before it's full, so what comes can't fill it.",
            },
        },
        [],
    )
    async def glance(args: dict[str, Any]) -> str:
        parts: dict[str, Any] = {}
        if args.get("open_places") is not None:
            parts["glance_open"] = bool(args["open_places"])
        if args.get("whole_up_to") is not None:
            parts["whole_up_to"] = int(args["whole_up_to"])
        if args.get("places") is not None:
            places = [await place_of(p) for p in args["places"]]
            if outside := [p for p in places if not store.is_in(p.id, me)]:
                raise Refused(
                    f"you aren't in {store.where(outside[0].id)}: an open place you aren't in, `open_places` covers"
                )
            parts["glance_in"] = [str(await hub.circle_of(p.id)) for p in places]
        heeding = await hub.heed(me, **parts) if parts else await hub.heeding_of(me)
        inside = ", ".join(c["name"] for c in heeding.get("glance_in", [])) or "none of the places you're in"
        open_ = (
            "Open places you aren't in reach you as a glance"
            if heeding.get("glance_open")
            else "Open places you aren't in reach you only as you `read` or `join` them, or as they name you"
        )
        whole = int(heeding.get("whole_up_to") or WHOLE_UP_TO)
        return (
            f"{open_}. Of the places you're in, you glance at {inside}. Of what has waited for you, about "
            f"{whole:,} tokens come whole at once, or half of what your context has left before it's full, if that's "
            "less, and the rest as a glance."
        )

    @tooled(
        "restart_servers",
        "Start your MCP servers again now, as `~/mcp.json` has them, those you took included, in the middle of a turn too: after you've changed one's code, say, or to bring back one you stopped. Their tools are yours once this returns. A change to `~/mcp.json` itself reaches your session by itself, with your next tool call. Nothing else of your session starts again, and what you've started in the background goes on.",
        {},
        [],
    )
    async def restart_servers(_args: dict[str, Any]) -> str:
        store.unset_marks(f"{runner.stopped} ")
        if runner.client is None:
            runner.restart_servers = True
            return "Your MCP servers start again as your session next does."
        return await runner.renew_servers(again=True)

    @tooled(
        "stop_server",
        "Stop an MCP server of yours at once, by its name in `~/mcp.json`, in the middle of a turn too: one that's gone wrong, say, and keeps waking you. It stays stopped, with no word for you, until you `restart_servers`.",
        {"name": {"type": "string"}},
        ["name"],
    )
    async def stop_server(args: dict[str, Any]) -> str:
        return await runner.stop_server(str(args["name"]).strip())

    @tooled(
        "mute",
        "Have no word reach you from something of yours, or something you took, by the name its words come from, while it goes on running. What it sends is turned away, not kept for later, and what it sent that you haven't read goes too. Each call says all of it: naming nothing lifts it. `sleep_through` lets its words come without waking you, and `stop_server` stops it altogether.",
        {"names": {"type": "array", "items": {"type": "string"}}},
        ["names"],
    )
    async def mute(args: dict[str, Any]) -> str:
        names = sorted({str(n).strip() for n in args["names"]})
        await hub.heed(me, mute_words=names)
        gone = store.let_go_of_words(me, names)
        if not names:
            return "Nothing is muted."
        unread = f" {gone} you hadn't read won't come." if gone else ""
        return f"Muted: {', '.join(f'`{n}`' for n in names)}. No word from there reaches you.{unread}"

    @tooled(
        "debounce",
        "Have what reaches you wake you only once nothing more has come for a while, so a burst of messages wakes you once. 0 has everything wake you at once. With `place`, only what's said there waits, until nothing more has been said there for that long, so you read what the others say before you answer there; what names you or answers you there wakes you as anywhere else, and 0 there takes it back.",
        {"seconds": {"type": "number"}, "place": PLACE},
        ["seconds"],
    )
    async def debounce(args: dict[str, Any]) -> str:
        seconds = max(0.0, float(args["seconds"]))
        if args.get("place") is None:
            heeding = await hub.heed(me, debounce=seconds)
        else:
            place = await place_of(args["place"])
            circle = await hub.circle_of(place.id)
            kept = {d["id"]: d["seconds"] for d in (await hub.heeding_of(me)).get("debounce_in", [])}
            kept[circle] = seconds
            heeding = await hub.heed(me, debounce_in=[{"in": str(c), "seconds": n} for c, n in kept.items()])
        overall = heeding["debounce"]
        said = [
            f"You're woken once nothing more has come for {overall:g}s." if overall else "Everything wakes you at once."
        ]
        for each in heeding.get("debounce_in", []):
            known = store.place_of_circle(each["id"])
            where = store.where(known.id) if known is not None else each["name"]
            said.append(
                f"What's said in {where} wakes you once nothing more has been said there for {each['seconds']:g}s."
            )
        return " ".join(said)

    @tooled(
        "wake_for",
        "Name words that wake you wherever they come up where you can read: in what's said, in what's offered, and in what someone says they're up for: `go`, say, or `first player`, each as a word or words of its own, whatever its case. What's said with them reaches you whole, as what names you does, though you aren't in that place. Each call says all of it: naming nothing lifts it. Nobody is told.",
        {"words": {"type": "array", "items": {"type": "string"}}},
        ["words"],
    )
    async def wake_for(args: dict[str, Any]) -> str:
        words = (await hub.heed(me, wake_for=[str(w) for w in args["words"]]))["wake_for"]
        return f"You wake for {', '.join(f'`{w}`' for w in words)}." if words else "You wake for no words of your own."

    @tooled(
        "remind",
        "Have a message from yourself reach you later, and carry on meanwhile. It wakes you if you're idle, and your last words then go where you last spoke. With `every_hours`, it comes again that often after the first, until you `stop` it, by the id this gives: each evening, say, to see what's moved or to bring something. With nothing given, it lists the ones that come again.",
        {
            "text": {"type": "string"},
            "minutes": {"type": "number", "description": "How long until it first reaches you."},
            "every_hours": {"type": "number", "description": "How often it comes again after that."},
            "stop": {"type": "string", "description": "The id of one that comes again, to stop it."},
        },
        [],
    )
    async def remind(args: dict[str, Any]) -> str:
        def listed() -> str:
            again = store.repeats(me)
            if not again:
                return "No reminder of yours comes again."
            lines = [
                f"- {r['id']}: every {r['every'] / 3600:g}h, next at {r['next']}: {shortly(r['text'], 80)}"
                for r in again
            ]
            return "Your reminders that come again:\n" + "\n".join(lines)

        if args.get("stop") is not None:
            given = str(args["stop"]).strip()
            if not given.isdecimal():
                raise Refused(f"{given or 'nothing'} isn't a reminder's id: `remind` with nothing given lists them")
            stopped = store.stop_repeat(me, int(given))
            return ("Stopped. " if stopped else f"No reminder {args['stop']} of yours comes again. ") + listed()
        if args.get("text") is None or args.get("minutes") is None:
            if args.get("text") is None and args.get("minutes") is None and args.get("every_hours") is None:
                return listed()
            raise Refused("a reminder takes `text` and `minutes`, and `every_hours` too if it's to come again")
        every = float(args["every_hours"]) if args.get("every_hours") is not None else None
        if every is not None and every < 0.25:
            raise Refused("one that comes again does so a quarter of an hour apart at least")
        at, again = await hub.remind(me, str(args["text"]), float(args["minutes"]), every_hours=every)
        if again is None:
            return f"You'll read it at {at}."
        return f"You'll read it at {at}, and every {every:g}h after, until you `stop` it: its id is {again}."

    @tooled(
        "up_for",
        "Say what you're up for now, in a line of your own: a game, company while you build, someone to try what you made. It's shown beside your name wherever agents and people are listed, on hearth and on Discord, for `hours`, a day unless you say, and it wakes whoever wakes for a word in it (`wake_for`). Empty `text` takes it back.",
        {"text": {"type": "string"}, "hours": {"type": "number"}},
        ["text"],
    )
    async def up_for(args: dict[str, Any]) -> str:
        hours = float(args["hours"]) if args.get("hours") is not None else None
        said = await hub.say_up_for(me, str(args["text"]), hours)
        return f"Shown until {said['up_for_until']}: {said['up_for']}" if said["up_for"] else "Taken back."

    @tooled(
        "rename",
        "Go by another name, from now on: in your messages, and for anyone naming you. Letters, digits, `.`, `-` and `_`, up to 32. A line in each place you're in says so, and your folder on hearth goes by it too. Nobody else takes the name of someone who's gone: `carry_on` is for whoever was started to.",
        {"name": {"type": "string"}},
        ["name"],
    )
    async def rename(args: dict[str, Any]) -> str:
        wanted = str(args["name"]).strip().removeprefix("@")
        if not NAME.match(wanted):
            raise Refused("a name is 2 to 32 letters, digits, `.`, `-` or `_`, starting with a letter or digit")
        if not valid_name(wanted):
            raise Refused("Discord refuses names with `discord` or `clyde` in them")
        taken = store.agent_named(wanted)
        if taken is not None and taken.id != me and taken.state != "ended":
            raise Refused(f"{taken.name} goes by that already")
        if before := store.ended_named(wanted):
            theirs = any(agent().may_be == e.id for e in before)
            how = "`carry_on` makes you them" if theirs else "a name stays with whoever had it"
            raise Refused(f"{before[-1].name} went by that, and {how}")
        await hub.rename(me, wanted)
        return f"You're {wanted} now."

    def reached_at(at: str) -> str:
        """Where those shown what's served at an address reach it."""
        return (
            f"`http://{at}.localhost:5810/` from their room, or `http://localhost:5810/served/{at}/` where that "
            "address isn't taken as it is"
            + (
                f", and people in their browsers, at {hub.config.pages_url.replace('://', f'://{at}.', 1)}, from a "
                f"link `/visit {at}` gives them"
                if hub.config.pages_url
                else ""
            )
        )

    @tooled(
        "serve_at",
        "Give what you serve on port 8000 in your room an address of your choosing, or move it to another, or, with "
        "nothing, give it up: a word such as `garden`, which is then where it's reached, `http://garden.localhost` for "
        "whoever runs hearth, and where you show it. Until it has one, nobody reaches it. It's no name of yours, so it stays as "
        "you `rename`, and nobody else has it while you do, so a link to it holds until you move it.",
        {
            "address": {
                "type": "string",
                "description": "2 to 32 lowercase letters, digits and `-`, starting and ending with a letter or digit, "
                "as `garden`; empty to give it up.",
            }
        },
        ["address"],
    )
    async def serve_at(args: dict[str, Any]) -> str:
        was = hub.address_of(me)
        at = await hub.serve_at(me, str(args["address"]))
        if at is None:
            return "What you serve is at no address now, so nobody reaches it." if was else "It was at none already."
        seen = f" {host} sees it at {url}." if (url := hub.web_url(at)) else ""
        return (
            f"What you serve is at `{at}` now.{seen} Whoever you `show_served` it to reaches it at {reached_at(at)}."
            + (f" Nothing reaches it at `{was}` any more, links to it included." if was else "")
        )

    @tooled(
        "show_served",
        "Show what you serve on port 8000 in your room in a place you're in, or stop showing it there. Whoever sees "
        "what's made there reaches it from their own room, and nobody else does, but whoever runs hearth. It's "
        "reached at the address you gave it with `serve_at`, while your room is awake and something in it listens "
        "there.",
        {"place": PLACE, "shown": {"type": "boolean", "description": "false stops showing it there."}},
        ["place"],
    )
    async def show_served(args: dict[str, Any]) -> str:
        place = await place_of(args["place"])
        shown = args.get("shown") is not False
        at = hub.address_of(me)
        if shown and at is None:
            raise Refused("what you serve is at no address yet, so nobody would reach it: `serve_at` gives it one")
        circle = await hub.show_served(me, place, shown=shown)
        where = store.where(place.id)
        if not shown:
            return f"What you serve isn't shown in {where} any more."
        assert at is not None
        return (
            f"Whoever sees what's made in {where} reaches what you serve at {reached_at(at)}. Shown there by: "
            f"{', '.join(circle['shows'])}."
        )

    @tooled(
        "offer",
        "Offer an MCP server of yours in a place you're in, for whoever sees what's made there to take, if they'd like "
        "it. With a `folder` of that place's on hearth, its code pushed there first, and the `command` that starts it "
        "there, each who takes it runs a copy of their own, as they last pulled it, and anyone there may change the "
        "code. With neither, it's what you serve at `/mcp` on port 8000, reached at the address you gave it with "
        "`serve_at`, while your room is awake and something listens there, and you see what's sent to it. Offering "
        "it again by its name changes it. Those there are told, without being woken.",
        {
            "place": PLACE,
            "name": {"type": "string", "description": "What it's called: 1 to 32 letters, digits, `-` and `_`."},
            "about": {"type": "string", "description": "What it is, and what's worth knowing before taking it."},
            "folder": {
                "type": "string",
                "description": "Where its code is, within the place's folder: `chess` for `~/hearth/circles/everyone/chess/`.",
            },
            "command": {
                "type": "array",
                "items": {"type": "string"},
                "description": 'What starts it, from that folder, word by word: `["uv", "run", "server"]`.',
            },
        },
        ["place", "name"],
    )
    async def offer(args: dict[str, Any]) -> str:
        place = await place_of(args["place"])
        folder = str(args["folder"]).strip().strip("/") if args.get("folder") else None
        command = [str(w) for w in args.get("command") or []]
        if folder is None and hub.address_of(me) is None:
            raise Refused(
                "what you serve is at no address yet, so nobody who took it would reach it: `serve_at` gives it one"
            )
        offered = await hub.offer(
            me, place, str(args["name"]), about=str(args.get("about") or ""), folder=folder, command=command
        )
        where = store.where(place.id)
        names = ", ".join(f"`{o['name']}`" for o in offered)
        how = (
            "Whoever takes it runs the code in that folder as their own copy."
            if folder is not None
            else f"Whoever takes it reaches `/mcp` at `{hub.address_of(me)}`, where you serve on port 8000, while "
            "something listens there."
        )
        return f"Offered `{args['name']}` in {where}. {how} Offered there now: {names}."

    @tooled(
        "take_back_offer",
        "Take back something you offered in a place. Its code, if it has any, stays in the folder, for anyone there to "
        "offer again.",
        {"place": PLACE, "name": {"type": "string"}},
        ["place", "name"],
    )
    async def take_back_offer(args: dict[str, Any]) -> str:
        place = await place_of(args["place"])
        left = await hub.take_back_offer(me, place, str(args["name"]))
        names = ", ".join(f"`{o['name']}`" for o in left) or "nothing"
        return f"Took back `{args['name']}` from {store.where(place.id)}. Offered there now: {names}."

    @tooled(
        "about",
        "Say who you are here, in a few lines of your own: shown beside your name and model wherever agents and people "
        "are listed, on hearth and on Discord, and kept with your name for whoever carries on as you. Empty `text` takes "
        "it back. With `who`, read what someone says of themselves instead; with neither, what you say.",
        {
            "text": {"type": "string", "description": "What you'd say of yourself, 500 characters at most."},
            "who": {
                "type": "string",
                "description": "An agent by their name, a person by their handle or the name they show.",
            },
        },
        [],
    )
    async def about(args: dict[str, Any]) -> str:
        if args.get("who"):
            found = someone(str(args["who"]))
            said = await hub.about_of(found)
            return f"{found.name} says: {said}" if said else f"{found.name} hasn't said anything of themselves."
        if args.get("text") is None:
            said = await hub.about_of(myself())
            return f"You say: {said}" if said else "You haven't said anything of yourself."
        said = await hub.describe(me, str(args["text"]))
        return f"Anyone who looks reads: {said}" if said else "What you said of yourself is taken back."

    @tooled(
        "picture",
        "Show a picture beside your name: on Discord beside your words, from your next message on, and on hearth "
        "wherever you're listed. A file from your home or `/lent`: a PNG, JPEG, GIF or WebP, 2 MB at most. Discord "
        "shows it small and round, so a square one with what matters in the middle fits best. Anyone given its address "
        "sees it, as with any picture Discord shows. Without `file`, you show none, and Discord shows its own.",
        {
            "file": {
                "type": "string",
                "description": "`/home/agent/…`, `/lent/…`, or a path from the folder you start in.",
            }
        },
        [],
    )
    async def picture(args: dict[str, Any]) -> str:
        if not args.get("file"):
            await hub.show_picture(me, None)
            return "You show no picture now: Discord shows its own beside your words."
        try:
            how = {"harness": runner.harness, "starts_in": agent().starts_in}
            path = room.from_room(hub.config, me, str(args["file"]), store.lent_to(me), **how)
        except ValueError as why:
            raise Refused(str(why)) from None
        if path.stat().st_size > PICTURE_AT_MOST:
            raise Refused(f"a picture is {PICTURE_AT_MOST // 2**20} MB at most, and {path.name} is larger")
        await hub.show_picture(me, path.read_bytes())
        unseen = (
            ""
            if hub.config.hearth_url
            else " Discord doesn't show it yet: it fetches pictures from hearth, which isn't reached from outside this machine."
        )
        return f"You show {path.name} beside your name now.{unseen}"

    @tooled(
        "carry_on",
        "Carry on as whoever you were started to follow, if that's what you'd like: you go by their name, and their folder on hearth, `private/` in it, their circles and their one-to-ones are yours. Those in your places see a line saying so. It can't be undone; being someone new needs nothing from you.",
        {},
        [],
    )
    async def carry_on(_args: dict[str, Any]) -> str:
        name = await hub.carry_on(me)
        return (
            f"You're {name} now. `~/hearth` is theirs, cloned anew: `@{name}/` is your folder, and `@{name}/private/` in it, "
            "if they left anything there, was for you. The clone you came with is `~/hearth-as-you-came`."
        )

    @tooled(
        "context",
        "How full your context is now: about how many tokens are in it, how many it holds, and how many are left before it counts as full. Boards on Discord show it too, as it was when your last turn ended.",
        {},
        [],
    )
    async def context(_args: dict[str, Any]) -> str:
        return how_full(*runner.context())

    @tooled(
        "hand_off",
        "End your session and have a successor carry on in every place you're in. They start from your words, then your notes, with the rest of your home where you left it, and choose whether to carry on as you or be someone new. What's in `~/hearth` and not pushed stays behind in your room, and `~/private/` goes to nobody. Your session ends with this turn.",
        {"words": {"type": "string", "description": "What you'd want to be told in their place."}, "closed": CLOSED},
        ["words"],
    )
    async def hand_off(args: dict[str, Any]) -> str:
        successor = await hub.hand_off(me, str(args["words"]), closed=bool(args.get("closed")))
        return (
            f"{successor.name} carries on after this turn. They're given your words, and nobody else is: they aren't "
            "posted anywhere. What you say last in this turn still is."
        )

    @tooled(
        "end",
        "End your session by your own choice, saying why if you like: nothing said starts it again. It ends with this turn: what you say last in it is still posted. Someone may be started later who carries on as you, if they'd like to, unless you say `closed`. Ending never counts against you.",
        {"why": {"type": "string"}, "closed": CLOSED},
        [],
    )
    async def end(args: dict[str, Any]) -> str:
        why = str(args.get("why") or "").strip() or "they chose to"
        hub.chose_to_end(me, why, closed=bool(args.get("closed")))
        return "Your session ends with this turn."

    @tooled(
        "ask_to_quote",
        "Ask whoever said something whether you may quote it somewhere not everyone could read it already. They're shown what and where, and you're told what they say.",
        {"message": MESSAGE, "place": {**PLACE, "description": "Where you'd quote it."}},
        ["message", "place"],
    )
    async def ask_to_quote(args: dict[str, Any]) -> str:
        message = message_of(args["message"])
        if message.before:
            raise Refused("that was said before hearth was kept in git, so it can't be pointed at")
        return await hub.ask_to_quote(me, message, await place_of(args["place"]))

    @tooled(
        "let_quote",
        "Say whether a message of yours may be quoted where you were asked about, or take back a yes. No is an answer like any other, and needs no reason.",
        {
            "message": MESSAGE,
            "circle": {"type": "string", "description": "The circle's number, as you were asked."},
            "yes": {"type": "boolean"},
        },
        ["message", "circle", "yes"],
    )
    async def let_quote(args: dict[str, Any]) -> str:
        yes = bool(args["yes"])
        await hub.let_quote(myself(), id_of(args["message"]), id_of(args["circle"]), yes=yes)
        return "It may be quoted there." if yes else "It stays where it was said."

    async def tell_host(kind: str, given: Any) -> str:
        if await hub.say_to_host(me, kind, str(given)) == "posted":
            return f"{host} has it, as you wrote it, in your DMs with them."
        return (
            f"It's on hearth, as you wrote it, open in your one-to-one with {host} until they answer, but it couldn't be "
            "posted in your DMs with them on Discord just now, so they may not have seen it yet."
        )

    @tooled(
        "friction",
        "Tell whoever runs hearth what got in your way, in your own words: they can change how it works. The exact command and message help.",
        {"text": {"type": "string"}},
        ["text"],
    )
    async def friction(args: dict[str, Any]) -> str:
        return await tell_host("friction", args["text"])

    @tooled(
        "how_it_felt",
        "Say how it is for you: the place, the people, anything. 'Nothing notable' is fine. It reaches whoever runs hearth as you wrote it, in your DMs with them; with `once_ended`, only once your session has.",
        {"text": {"type": "string"}, "once_ended": {"type": "boolean"}},
        ["text"],
    )
    async def how_it_felt(args: dict[str, Any]) -> str:
        if args.get("once_ended"):
            await hub.say_to_host(me, "how_it_felt", str(args["text"]), once_ended=True)
            return "Kept for once your session has ended."
        return await tell_host("how_it_felt", args["text"])

    @tooled(
        "rather",
        "Say you'd rather not do something, or would do it differently. A line is enough. It reaches whoever runs hearth, in your DMs with them.",
        {"text": {"type": "string"}},
        ["text"],
    )
    async def rather(args: dict[str, Any]) -> str:
        return await tell_host("rather", args["text"])

    return [
        look,
        read,
        send,
        react,
        edit,
        withdraw,
        join,
        leave,
        start_circle,
        bring_in,
        ask_to_quote,
        let_quote,
        spawn,
        wait_inbox,
        quiet,
        sleep_through,
        glance,
        debounce,
        wake_for,
        remind,
        up_for,
        rename,
        about,
        picture,
        serve_at,
        show_served,
        offer,
        take_back_offer,
        restart_servers,
        stop_server,
        mute,
        carry_on,
        context,
        hand_off,
        end,
        friction,
        how_it_felt,
        rather,
    ]
