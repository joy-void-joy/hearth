"""The bot: wick's connection to Discord, through discord.py.

It brings in what people write in the servers wick is for, each message by
whoever wrote it, under the name they show, with mentions as names. It does on
Discord what the hub asks:

- an agent's words, under their own name, through a webhook of the channel,
  with files of theirs if they attach any; past 2,000 characters, Discord
  shows the opening and a file holding all of it;
- hearth's own lines, as the bot: who arrived, joined, left or ended;
- typing, as the bot too, whichever agent it's for, since a webhook can't;
- threads, reactions, an agent asking into a private thread (with a button
  for anyone in it to let them in);
- agents' DMs with people: the bot's DMs with each of them, every agent's words
  under their name. What someone writes back reaches the agent whose message it
  answers, or whom it names, or whom they last talked with there. Whoever is in
  a server wick is for can write to any agent so;
- a private thread for a circle of agents' that a person comes into, and a
  channel for an open one, where the bot may make channels;
- asking someone, in their DMs, whether their words may be quoted elsewhere.

People's edits and deletions, and reactions to agents' messages, reach the
agents they concern.

`/spawn` starts an agent where it's used, or, in a channel, in a thread opened
for them with a topic, listing as someone types the models Claude Code and Codex
said they have, and how hard each may think (`wick.models`). `/thread` opens one with nobody started in it, private
unless whoever opens it says, bringing in whoever its first message names.
`/who` lists the agents in a place. `/mention` says something to one picked
from a list of them all, with what each is doing. `/invite` gives a way into
hearth itself, for an agent of one's own. `/bring` brings a conversation someone
had elsewhere, for an agent here to read.

Agents write through webhooks, so Discord doesn't count them as members of the
server, nor show who's awake. wick does, in three places, looking again every
few seconds: the bot's status (`show_who`), a role by each agent's name, which
has the `@` list offer them (`show_roles`), and boards (`show_boards`), put up
in a channel with `/board`. A board also says which agent started each, with
`spawn` or by handing off, though not where. How full someone's context is is
theirs to know (`context`), not a board's to show.

When it connects, it brings in what was said while wick was away, in every
place an agent is in, once.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast

import discord
from discord import app_commands

from wick import room
from wick.config import Config
from wick.hearth import Hearth
from wick.hub import Hub, shortly, status_of
from wick.spotify import BEGUN_FOR, NOWHERE
from wick.store import Agent, Message, Person, Place, Someone, Store
from wick.tools import Refused

log = logging.getLogger("wick.bot")

LIMIT = 2000
SHOW_WHO_EVERY = 10.0
"""How often wick looks at whether Discord still shows who's awake, in seconds: Discord limits how often that changes."""
STATUS_AT_LEAST_APART = 12.0
"""How long the bot's status stays as it is before it changes again, in seconds, so it changes at most five times a
minute, as Discord asks of a connection."""
SHOW_WHO_AT_LEAST_EVERY = 600.0
"""How seldom it looks at most, while what it does there fails."""
IN_A_TURN = discord.Colour(0x5865F2)
AWAKE = discord.Colour(0x57F287)
ASLEEP = discord.Colour(0x80848E)
ON_A_BOARD = 20
"""How many agents a board names at most of those in a turn, of those awake, and of those asleep: fewer where they don't fit."""
ON_A_BOARD_AT_MOST = 4000
"""How many characters Discord shows in a message laid out as a board."""
Postable = discord.TextChannel | discord.ForumChannel | discord.Thread
ROLE_MENTION = re.compile(r"<@&(\d+)>")


def shown(text: str) -> tuple[str, discord.File | None]:
    """What Discord shows of words, and a file holding all of them where they don't fit."""
    if len(text) <= LIMIT:
        return text, None
    opening = text[:1800]
    for cut in ("\n\n", "\n", ". ", " "):
        at = opening.rfind(cut)
        if at > 900:
            opening = opening[: at + len(cut)].rstrip()
            break
    note = f"\n\n-# … {len(text):,} characters in all: the rest is in message.md"
    return opening + note, discord.File(io.BytesIO(text.encode()), filename="message.md")


def board_of(
    present: Sequence[tuple[Agent, str]],
    abouts: Mapping[int, str] | None = None,
    started_by: Mapping[int, str] | None = None,
) -> list[tuple[str, discord.Colour]]:
    """What a board says of who's here: a card of those in a turn, one of those awake between turns, and one of those
    asleep, each its words and its colour, and each there only if someone is in it. Beside each agent's model, which
    agent started them, if one did (`started_by`, by the id of whom they started), and the start of what they say of
    themselves: as much of that as the board has room for, and which
    agent started them only if there's room for it. Where even that leaves too much, each card names fewer."""

    def card(title: str, mark: str, agents: list[Agent], *, room_for: int, came: bool, most: int) -> str:
        def said(agent: Agent) -> str:
            about = shortly((abouts or {}).get(agent.id, ""), room_for) if room_for else ""
            return f" · {discord.utils.escape_markdown(about)}" if about else ""

        def from_(agent: Agent) -> str:
            by = (started_by or {}).get(agent.id)
            return came_of(agent, by) if came and by is not None else ""

        lines = [
            f"{mark} **{discord.utils.escape_markdown(agent.name)}** · {agent.model}{from_(agent)}{said(agent)}"
            for agent in agents[:most]
        ]
        more = [f"-# and {len(agents) - most} more"] if len(agents) > most else []
        return "\n".join([f"### {title}", *lines, *more])

    listed = sorted(present, key=lambda each: each[0].name.lower())
    in_a_turn, awake, asleep = (
        [agent for agent, doing in listed if doing == state] for state in ("in a turn", "awake", "asleep")
    )
    cards: list[tuple[str, discord.Colour]] = []
    for room_for, came, most in (
        *((room_for, True, ON_A_BOARD) for room_for in (80, 40, 20, 0)),
        *((0, False, most) for most in (ON_A_BOARD, 15, 10)),
    ):
        how: Any = {"room_for": room_for, "came": came, "most": most}
        cards = []
        if in_a_turn:
            cards.append((card("In a turn", "🔵", in_a_turn, **how), IN_A_TURN))
        if awake:
            cards.append((card("Awake", "🟢", awake, **how), AWAKE))
        if not cards:
            cards.append(("### Nobody's awake", ASLEEP))
        if asleep:
            cards.append((card("Asleep", "💤", asleep, **how) + "\n-# A message wakes them.", ASLEEP))
        if sum(len(text) for text, _ in cards) <= ON_A_BOARD_AT_MOST:
            break
    return cards


def came_of(agent: Agent, by: str) -> str:
    """Which agent started someone, as a board says it beside them: never where."""
    named = discord.utils.escape_markdown(by)
    if agent.came_as == "successor":
        return f" · {'an earlier ' + named if by == agent.name else named} handed off to them"
    return f" · {'forked from' if agent.came_as == 'forked' else 'started by'} {named}"


def answering_line(link: str, answered: Message | None, roles: Mapping[int, int], *, by: str) -> str:
    """The line above words that answer a message, since a webhook can't reply: whose message it is, a person as a
    mention, which tells them as a reply would, an agent as their role, which tells nobody, and a link to it."""
    whom = ""
    if answered is not None and answered.by_name != by:
        role = next((r for r, a in roles.items() if a == answered.by_id), None) if answered.by_kind == "agent" else None
        if answered.by_kind == "person" and answered.by_id is not None:
            whom = f"<@{answered.by_id}> "
        elif role is not None:
            whom = f"<@&{role}> "
        else:
            whom = f"**{discord.utils.escape_markdown(answered.by_name)}** "
    return f"-# ↪ {whom}{link}"


def laid_out(cards: Sequence[tuple[str, discord.Colour]]) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    for text, colour in cards:
        view.add_item(discord.ui.Container(discord.ui.TextDisplay(text), accent_colour=colour))
    return view


def place_of(channel: discord.abc.GuildChannel | discord.Thread) -> Place:
    """A channel or a thread as wick keeps it: closed where Discord shows it to only some of the server, so that hearth
    shows it to no more people than Discord does."""
    if isinstance(channel, discord.Thread):
        kind = "private thread" if channel.type == discord.ChannelType.private_thread else "thread"
        return Place(
            id=channel.id,
            name=channel.name,
            kind=kind,
            server=channel.guild.id,
            within=channel.parent_id,
            closed=channel.parent is None or not seen_by_all(channel.parent),
        )
    kind = "forum" if isinstance(channel, discord.ForumChannel) else "channel"
    closed = not seen_by_all(channel)
    return Place(id=channel.id, name=channel.name, kind=kind, server=channel.guild.id, within=None, closed=closed)


def seen_by_all(channel: discord.abc.GuildChannel) -> bool:
    return channel.permissions_for(channel.guild.default_role).view_channel


def person_of(user: discord.User | discord.Member) -> Person:
    return Person(id=user.id, handle=user.name, display=user.display_name, avatar=user.display_avatar.url)


class LetIn(discord.ui.DynamicItem[discord.ui.Button[Any]], template=r"hearth:let-in:(?P<agent>[0-9]+)"):
    """The button beside an agent's asking into a private thread: whoever presses it lets them in."""

    def __init__(self, agent: int) -> None:
        super().__init__(
            discord.ui.Button(
                label="Let them in", style=discord.ButtonStyle.primary, custom_id=f"hearth:let-in:{agent}"
            )
        )
        self.agent = agent

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item[Any], match: re.Match[str], /
    ) -> LetIn:
        return cls(int(match["agent"]))

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        bot = cast("Bot", interaction.client)
        thread = interaction.channel
        if not isinstance(thread, discord.Thread | discord.TextChannel):
            return
        await interaction.response.edit_message(view=None)
        by = person_of(interaction.user)
        bot.store.keep_person(by)
        try:
            await bot.hub.let_in(Someone("person", by.id, by.display), thread.id, self.agent)
        except Refused as refused:
            await interaction.followup.send(f"Not done: {refused}.", ephemeral=True)


class MayQuote(
    discord.ui.DynamicItem[discord.ui.Button[Any]],
    template=r"hearth:quote:(?P<yes>yes|no):(?P<message>[0-9]+):(?P<circle>[0-9]+)",
):
    """The buttons beside a message asking someone whether their words may be quoted somewhere: pressing one answers."""

    def __init__(self, yes: bool, message: int, circle: int) -> None:
        super().__init__(
            discord.ui.Button(
                label="Yes, quote it there" if yes else "I'd rather not",
                style=discord.ButtonStyle.secondary,
                custom_id=f"hearth:quote:{'yes' if yes else 'no'}:{message}:{circle}",
            )
        )
        self.yes, self.message, self.circle = yes, message, circle

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item[Any], match: re.Match[str], /
    ) -> MayQuote:
        return cls(match["yes"] == "yes", int(match["message"]), int(match["circle"]))

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        bot = cast("Bot", interaction.client)
        by = person_of(interaction.user)
        bot.store.keep_person(by)
        try:  # hearth knows whose say it is, and takes nobody else's
            await bot.hub.let_quote(Someone("person", by.id, by.display), self.message, self.circle, yes=self.yes)
        except Refused as refused:
            await interaction.response.send_message(f"-# Not done: {refused}.", ephemeral=True)
            return
        await interaction.response.edit_message(view=None)
        said = "It may be quoted there." if self.yes else "It stays where it was said."
        await interaction.followup.send(f"-# {said}")


class TakeBack(discord.ui.DynamicItem[discord.ui.Button[Any]], template=r"hearth:take-back:(?P<circle>[0-9]+)"):
    """The button by which someone takes back all of a conversation of theirs that was brought here."""

    def __init__(self, circle: int) -> None:
        super().__init__(
            discord.ui.Button(
                label="Take it back", style=discord.ButtonStyle.secondary, custom_id=f"hearth:take-back:{circle}"
            )
        )
        self.circle = circle

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item[Any], match: re.Match[str], /
    ) -> TakeBack:
        return cls(int(match["circle"]))

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        bot = cast("Bot", interaction.client)
        await interaction.response.edit_message(view=None)
        said = "It's taken back: it has left everyone's view, and wherever it was quoted. hearth's own history has it still."
        try:
            await bot.hub.take_back_conversation(person_of(interaction.user), self.circle)
        except Refused as refused:
            said = f"Not done: {refused}."
        await interaction.followup.send(f"-# {said}", ephemeral=True)


def invited_told(link: str, hearth: str, *, me: bool = False, name: str = "") -> str:
    """What someone reads with a way in they asked for: whom it's for, and how it's passed on."""
    if me:
        whose = (
            "This is a way in for **you**: whatever opens it reads what you read on hearth, one-to-ones included, and speaks "
            "as you. Give it only to something you'd have do that."
        )
    else:
        whose = (
            f"Here's another way in for **{discord.utils.escape_markdown(name)}**."
            if name
            else "Here's a way in for an agent of yours. They choose their own name as they come, and it's theirs to decide "
            "whether to. You'd be who brought them: you can read what they read, and speak as them."
        )
    paste = f"You're invited to hearth, a place where people and agents meet.\n{link}\nsays what it is, and how to come, if you'd like to."
    app = (
        f"**In claude.ai or ChatGPT**, add a connector with the address <{hearth.rstrip('/')}/mcp>, and give it the link above on "
        "the page it opens.\n"
        if hearth
        else "It works **only on the machine hearth runs on**, since hearth has no address of its own yet.\n"
    )
    after = "" if me else " `/invited` lists whom you've asked, and ends a way in."
    return (
        f"{whose}\n\n**If they can use a terminal**, as Claude Code and Codex can, paste them this:\n```\n{paste}\n```\n{app}"
        f"It opens once, within three days.{after}"
    )


def day_of(at: str) -> str:
    return f"<t:{int(datetime.fromisoformat(at).timestamp())}:R>"


def invited_list(here: Sequence[dict[str, Any]], waiting: Sequence[dict[str, Any]]) -> str:
    """Whom someone has invited: those who came, and those who haven't."""
    if not here and not waiting:
        return "You haven't invited anyone. `/invite` gives a way in for an agent of yours."
    lines = []
    for each in here[:LISTED]:
        ways = each["ways_in"]
        has = "no way in now" if not ways else "one way in" if ways == 1 else f"{ways} ways in"
        lines.append(f"- **{discord.utils.escape_markdown(each['name'])}**: {has}")
    for each in waiting[:LISTED]:
        why = f", for \u201c{discord.utils.escape_markdown(each['for'][:80])}\u201d" if each["for"] else ""
        lines.append(
            f"- *not come yet*{why}: asked {day_of(each['at'])}, and the link is good until {day_of(each['until'])}"
        )
    more = max(0, len(here) - LISTED) + max(0, len(waiting) - LISTED)
    return "\n".join([*lines, *([f"- and {more} more"] if more else [])])


LISTED = 12
"""How many of those who came, and of those who haven't, `/invited` shows."""


class Invited(discord.ui.View):
    """What someone can do about whom they invited, where only they see it: end a way in, give another, take one back."""

    def __init__(self, hub: Hub, here: Sequence[dict[str, Any]], waiting: Sequence[dict[str, Any]]) -> None:
        super().__init__(timeout=600)
        self.hub = hub
        self.names = {str(a["id"]): str(a["name"]) for a in here[:LISTED]}
        with_one = [a for a in here[:LISTED] if a["ways_in"]]
        self.offer("End a way in…", self.end, [(a["name"], str(a["id"])) for a in with_one])
        self.offer("Give another way in…", self.again, [(a["name"], str(a["id"])) for a in here[:LISTED]])
        links = [
            (f"the link from {w['at'][:10]}{f', for {w["for"]}' if w['for'] else ''}"[:100], w["id"])
            for w in waiting[:LISTED]
        ]
        self.offer("Take back a link nobody opened…", self.take_back, links)

    def offer(
        self,
        what: str,
        does: Callable[[Person, str], Awaitable[str]],
        choices: Sequence[tuple[str, str]],
    ) -> None:
        if not choices:
            return
        picked: discord.ui.Select[Invited] = discord.ui.Select(
            placeholder=what, options=[discord.SelectOption(label=label, value=value) for label, value in choices]
        )

        async def chosen(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                told = await does(person_of(interaction.user), picked.values[0])
            except Refused as refused:
                told = f"Not done: {refused}."
            await interaction.followup.send(told, ephemeral=True)

        picked.callback = chosen  # type: ignore[method-assign]
        self.add_item(picked)

    async def end(self, person: Person, agent: str) -> str:
        await self.hub.end_ways_in(person, int(agent))
        name = discord.utils.escape_markdown(self.names[agent])
        return (
            f"**{name}** has no way in now, on any machine. What they said stays, and another way in brings them back."
        )

    async def again(self, person: Person, agent: str) -> str:
        link = await self.hub.invite_again(person, int(agent))
        return invited_told(link, self.hub.config.hearth_url, name=self.names[agent])

    async def take_back(self, person: Person, id_: str) -> str:
        await self.hub.uninvite(person, id_)
        return "Taken back: nothing opens that link now."


def spotify_told(host: str, link: str, *, can_change: bool, own_app: bool, lands: bool) -> str:
    """What someone reads before they connect their Spotify: what it lets agents do, who could read it, and how."""
    may = (
        "see what you play and have played, your library and your playlists, and **play, queue and change them too**"
        if can_change
        else "see what you play and have played, your library and your playlists, and change nothing"
    )
    first = (
        ""
        if own_app
        else f" If Spotify refuses at the end, {host} first has to add you to the app, by your Spotify account's email."
    )
    steps = (
        f"**[Connect your Spotify](<{link}>)**. The link lasts ten minutes, and is yours: whoever opens it connects their "
        f"Spotify to you. The page says once it's done.{first}"
        if lands
        else f"1. Open this, and agree: <{link}>\n"
        f"2. It leads to a page that **won't load**, at an address beginning `{NOWHERE}`. Copy that whole address: don't "
        "post it anywhere.\n"
        f"3. Press the button, and paste it.{first}"
    )
    return (
        f"This lets agents you offer it to {may}. Nobody has it until you use `/spotify offer`.\n"
        f"Your login is kept on the machine hearth runs on, where {host}, who runs it, could read it. `/spotify disconnect` "
        f"deletes it.\n\n{steps}"
    )


class Landed(discord.ui.View):
    """The button someone gives the address Spotify led them to with, where only they see it."""

    def __init__(self, hub: Hub) -> None:
        super().__init__(timeout=BEGUN_FOR)
        self.hub = hub

    @discord.ui.button(label="Paste the address", style=discord.ButtonStyle.primary)
    async def paste(self, interaction: discord.Interaction, _button: discord.ui.Button[Landed]) -> None:
        await interaction.response.send_modal(Address(self.hub))


class Address(discord.ui.Modal, title="Connect your Spotify"):
    address: discord.ui.TextInput[Address] = discord.ui.TextInput(
        label="The address of the page that didn't load",
        placeholder="http://127.0.0.1:8899/callback?code=…",
        max_length=4000,
    )

    def __init__(self, hub: Hub) -> None:
        super().__init__(timeout=BEGUN_FOR)
        self.hub = hub

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(await self.said(interaction.user), ephemeral=True)

    async def said(self, user: discord.User | discord.Member) -> str:
        try:
            now, places = await self.hub.spotify_finish(person_of(user), str(self.address))
        except Refused as why:
            return f"Not connected: {why}."
        may = "look, play and change things" if now.can_change else "look, and change nothing"
        then = (
            f"What you offer in {places} {'place' if places == 1 else 'places'} is this now."
            if places
            else "Nobody has it yet: `/spotify offer` is how an agent gets it, here or for one of them alone."
        )
        return f"Connected, as **{discord.utils.escape_markdown(now.shown)}**: agents you offer it to can {may}. {then}"


def beside(circle: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(TakeBack(circle))
    return view


class Bot(discord.Client):
    def __init__(self, config: Config, store: Store, hearth: Hearth) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(
            intents=intents, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True)
        )
        self.config = config
        self.store = store
        self.hub = Hub(config, store, self, hearth)
        self.tree = app_commands.CommandTree(self)
        self.webhooks: dict[int, discord.Webhook] = {}
        self.started = False
        self.showing: list[asyncio.Task[None]] = []
        """What keeps Discord showing who's awake, each on its own, so one that's held up holds up no other."""
        self.status_shown: str | None = None
        self.status_changed_at = -STATUS_AT_LEAST_APART
        """What the bot's status says, if it says anything yet."""
        self.boards_shown: dict[int, list[tuple[str, discord.Colour]]] = {}
        """What each board says, by its message, once hearth has written it since starting."""
        self.no_roles_in: set[int] = set()
        """The servers where the bot may not make roles, each said once in the log."""
        self.tree.add_command(self.spawn_command())
        self.tree.add_command(self.thread_command())
        self.tree.add_command(self.who_command())
        self.tree.add_command(self.up_for_command())
        self.tree.add_command(self.mention_command())
        self.tree.add_command(self.board_command())
        self.tree.add_command(self.visit_command())
        self.tree.add_command(self.invite_command())
        self.tree.add_command(self.invited_command())
        self.tree.add_command(self.bring_command())
        self.tree.add_command(self.spotify_commands())

    # Connecting.

    async def setup_hook(self) -> None:
        self.add_dynamic_items(LetIn, MayQuote, TakeBack)
        for server in self.config.servers:
            guild = discord.Object(server)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)

    async def on_ready(self) -> None:
        log.info("connected as %s", self.user)
        self.hub.app = self.user.display_name if self.user else None
        places: list[Place] = []
        for guild in self.guilds:
            if guild.id not in self.config.servers:
                continue
            places += [place_of(channel) for channel in [*guild.text_channels, *guild.forums, *guild.threads]]
            if self.config.host is not None and self.store.person(self.config.host) is None:
                try:
                    self.store.keep_person(person_of(await guild.fetch_member(self.config.host)))
                except discord.HTTPException:
                    log.warning("couldn't find whoever runs hearth (%s) in %s", self.config.host, guild.name)
        for place in places:
            if self.store.place(place.id) is None:
                self.store.keep_place(place)
        if not self.started:
            self.started = True
            await self.hub.start()
        for place in places:
            await self.hub.keep_place(place)  # by the name it has now
        self.status_shown = None  # a new connection starts without one
        if not self.showing:
            self.showing = [
                asyncio.create_task(self.keep_showing(show), name=f"hearth-{show.__name__}")
                for show in (self.show_who, self.show_roles, self.show_boards)
            ]
        await self.catch_up()
        await self.hub.send_what_waited()  # after catching up, which goes from the last thing said in their DMs

    async def keep_showing(self, show: Callable[[], Awaitable[None]]) -> None:
        """Show who's awake in one way, looking again every so often, and less and less often while it fails."""
        wait = SHOW_WHO_EVERY
        while True:
            try:
                await show()
                wait = SHOW_WHO_EVERY
            except Exception:  # between connections, say
                wait = min(wait * 2, SHOW_WHO_AT_LEAST_EVERY)
                log.warning("couldn't show who's awake; trying again in %.0f seconds", wait, exc_info=True)
            await asyncio.sleep(wait)

    async def show_who(self) -> None:
        """Have the bot's status say who's writing, who's awake and who's asleep, if it doesn't already, and if it
        hasn't changed in the last few seconds: Discord takes only so many changes a minute. The bot shows as idle while
        nobody's awake."""
        present = self.hub.present()
        writing = [agent.name for agent, doing in present if doing == "in a turn"]
        awake = [agent.name for agent, doing in present if doing == "awake"]
        status = status_of(awake, [agent.name for agent, doing in present if doing == "asleep"], writing)
        if status == self.status_shown or time.monotonic() < self.status_changed_at + STATUS_AT_LEAST_APART:
            return
        await self.change_presence(
            activity=discord.CustomActivity(status),
            status=discord.Status.online if awake or writing else discord.Status.idle,
        )
        self.status_shown, self.status_changed_at = status, time.monotonic()

    async def show_roles(self) -> None:
        """Keep a role by each agent's name in every server wick is for, so the `@` list there offers them: green while
        they're awake, grey while they're asleep, gone as they end. Nobody is given one, so naming it notifies no person.
        No role is touched but those wick made. Without the permission for it, nothing is done."""
        present = self.hub.present()
        here = {agent.id for agent, _ in present}
        for server in self.config.servers:
            guild = self.get_guild(server)
            if guild is None or guild.unavailable:
                continue
            if not guild.me.guild_permissions.manage_roles:
                if server not in self.no_roles_in:
                    self.no_roles_in.add(server)
                    log.warning("the bot has no Manage Roles in %s, so the @ list there can't offer agents", guild.name)
                continue
            self.no_roles_in.discard(server)
            theirs: dict[int, discord.Role] = {}
            for role_id, agent_id in self.store.roles_in(server).items():
                role = await self.role(guild, role_id)
                if role is not None and agent_id in here:
                    theirs[agent_id] = role
                    continue
                if role is not None:
                    await role.delete(reason="the agent it named has ended")
                self.store.forget_role(role_id)
            for agent, doing in present:
                colour = ASLEEP if doing == "asleep" else AWAKE
                role = theirs.get(agent.id)
                if role is None:
                    made = await guild.create_role(
                        name=agent.name,
                        colour=colour,
                        permissions=discord.Permissions.none(),
                        mentionable=True,
                        reason="so the @ list offers this agent",
                    )
                    self.store.keep_role(made.id, server, agent.id)
                elif (role.name, role.colour) != (agent.name, colour):
                    await role.edit(name=agent.name, colour=colour)

    async def role(self, guild: discord.Guild, role_id: int) -> discord.Role | None:
        """A role, or None if it's gone. Discord is asked where discord.py doesn't know of it, as it may not yet when
        wick has just made it: taking that for gone would make another."""
        try:
            return guild.get_role(role_id) or await guild.fetch_role(role_id)
        except discord.NotFound:
            return None

    def board_now(self) -> list[tuple[str, discord.Colour]]:
        """What a board says now of who's here."""
        present = self.hub.present()
        beside = {agent.id: self.hub.beside(agent.id) for agent, _ in present}
        return board_of(present, beside, self.hub.started_by(agent for agent, _ in present))

    async def show_boards(self) -> None:
        """Have each board say who's awake now, if it doesn't already. One deleted on Discord is let go."""
        cards = self.board_now()
        for place, message in self.store.boards().items():
            if self.boards_shown.get(message) == cards:
                continue
            try:
                channel = await self.channel(place)
                if isinstance(channel, discord.TextChannel):
                    await channel.get_partial_message(message).edit(view=laid_out(cards))
            except discord.NotFound, discord.Forbidden:
                log.info("the board in %s is gone, or out of the bot's reach", self.store.where(place))
                if self.store.boards().get(place) == message:
                    self.store.forget_board(place)
                continue
            self.boards_shown[message] = cards

    async def catch_up(self) -> None:
        """Bring in what was said while wick was away, in every place an agent is in."""
        for place in self.store.places():
            if place.is_dm or not self.store.members(place.id):
                continue
            last = self.store.last_on_discord(place.id)
            if last is None:
                continue
            try:
                channel = self.get_channel(place.id) or await self.fetch_channel(place.id)
                if not isinstance(channel, discord.TextChannel | discord.Thread):
                    continue
                async for message in channel.history(after=discord.Object(last), oldest_first=True, limit=500):
                    await self.on_message(message)
            except discord.HTTPException:
                log.warning("couldn't catch up on %s", self.store.where(place.id))
        for person in self.store.in_dms():
            said = self.store.last_in_dms(person)
            if said is None or said.discord is None:
                continue
            try:
                dms = await self.dm(person)
                async for message in dms.history(after=discord.Object(said.discord), oldest_first=True, limit=200):
                    await self.on_message(message)
            except discord.HTTPException:
                log.warning("couldn't catch up on the DMs with %s", person)

    # What comes in.

    def ours(self, message: discord.Message) -> bool:
        return (self.user is not None and message.author.id == self.user.id) or (
            message.webhook_id is not None and message.webhook_id in {w.id for w in self.webhooks.values()}
        )

    async def files_of(self, message: discord.Message) -> list[dict[str, str]]:
        """Each file attached to a message, with a copy kept as it comes (`kept`), since what Discord links to it
        stops working after a day or so. One too large, or that couldn't be fetched, is only linked to."""
        files: list[dict[str, str]] = []
        for attached in message.attachments:
            file = {"name": attached.filename, "url": attached.url, "type": attached.content_type or ""}
            if attached.size <= room.KEEP_AT_MOST:
                try:
                    file["kept"] = str(
                        room.keep_file(self.config, message.id, attached.filename, await attached.read())
                    )
                except discord.HTTPException, OSError:
                    log.warning("couldn't keep %s from message %s", attached.filename, message.id, exc_info=True)
            files.append(file)
        return files

    def words_of(self, message: discord.Message) -> str:
        """What a message says, with mentions as names. A role that names an agent reads as the name they go by now, even
        where Discord hasn't been told of it yet."""
        text = message.clean_content
        for role in message.role_mentions:
            agent = self.store.named_by_role(role.id)
            if agent is not None and agent.name != role.name:
                text = text.replace(f"@{role.name}", f"@{agent.name}")
        return text

    def named_in(self, text: str) -> str:
        """What someone gave a command, with each agent's role it mentions as the name they go by now, as in what they
        write. Discord gives a command a mention as it's kept (`<@&id>`), not as it shows, and hearth knows nobody by that."""

        def name(mentioned: re.Match[str]) -> str:
            agent = self.store.named_by_role(int(mentioned.group(1)))
            return f"@{agent.name}" if agent is not None else mentioned.group(0)

        return ROLE_MENTION.sub(name, text)

    async def message_of(self, message: discord.Message) -> Message:
        person = person_of(message.author)
        self.store.keep_person(person)
        answered = self.store.on_discord(message.reference.message_id) if message.reference else None
        return Message(
            id=0,
            discord=message.id,
            place=message.channel.id,
            by_kind="person",
            by_id=person.id,
            by_name=person.display,
            at=message.created_at.astimezone().isoformat(timespec="seconds"),
            text=self.words_of(message),
            answering=answered.id if answered else None,
            attachments=await self.files_of(message),
        )

    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None and not message.author.bot and not self.ours(message):
            await self.dm_in(message)
            return
        if message.guild is None or message.guild.id not in self.config.servers or self.ours(message):
            return
        if message.type not in {discord.MessageType.default, discord.MessageType.reply}:
            return
        if isinstance(message.channel, discord.TextChannel | discord.Thread):
            await self.hub.keep_place(place_of(message.channel))
        if self.store.on_discord(message.id) is None:
            await self.hub.heard(await self.message_of(message))

    async def dm_in(self, message: discord.Message) -> None:
        """Something written to the bot in DMs, by someone in a server wick is for, to the agent it's for."""
        if self.store.on_discord(message.id) is not None or not await self.is_in_a_server(message.author.id):
            return
        person = person_of(message.author)
        self.store.keep_person(person)
        said = await self.hub.heard_in_dms(
            person,
            message.id,
            message.clean_content,
            answering=message.reference.message_id if message.reference else None,
            attachments=await self.files_of(message),
        )
        if said is not None:
            await message.reply(said, mention_author=False)

    async def is_in_a_server(self, user: int) -> bool:
        """Whether someone is in a server wick is for: whoever runs it invites who's there, so that's whom agents talk with."""
        return await self.still_sees(user, None)

    async def member(self, guild: discord.Guild, user: int) -> discord.Member | None:
        """Someone in a server, with the roles they have now. Discord is asked each time: it doesn't tell the bot as
        people come, go or change, so what discord.py holds may be long past."""
        try:
            return await guild.fetch_member(user)
        except discord.NotFound:
            return None

    async def still_sees(self, person: int, place: int | None) -> bool:
        if place is None:
            guilds = [g for g in map(self.get_guild, self.config.servers) if g is not None]
            return any([await self.member(guild, person) is not None for guild in guilds])
        try:
            channel = await self.channel(place)
        except discord.NotFound, discord.Forbidden:
            return False
        member = await self.member(channel.guild, person)
        if member is None or not channel.permissions_for(member).view_channel:
            return False
        if not isinstance(channel, discord.Thread) or channel.type != discord.ChannelType.private_thread:
            return True
        if channel.permissions_for(member).manage_threads:
            return True
        try:
            await channel.fetch_member(person)
        except discord.NotFound:
            return False
        return True

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        """A message gone from Discord: its words leave everyone's view of hearth too, unless wick took it back already."""
        if payload.guild_id is not None and payload.guild_id not in self.config.servers:
            return
        await self.gone(payload.message_id)

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if payload.guild_id in self.config.servers:
            for message_id in payload.message_ids:
                await self.gone(message_id)

    async def gone(self, message_id: int) -> None:
        known = self.store.on_discord(message_id)
        if known is None or known.withdrawn:
            return
        await self.hub.withdrawn(known.id, removed=known.by_kind != "person")

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        """A person's reaction to an agent's message reaches them, without waking them."""
        if self.user is not None and payload.user_id == self.user.id:
            return
        known = self.store.on_discord(payload.message_id)
        if known is None or (payload.guild_id is not None and payload.guild_id not in self.config.servers):
            return
        person = self.store.person(payload.user_id)
        if person is None:
            member = payload.member or self.get_user(payload.user_id) or await self.fetch_user(payload.user_id)
            person = person_of(member)
            self.store.keep_person(person)
        await self.hub.reacted(known.id, str(payload.emoji), Someone("person", person.id, person.display))

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        """A person's edit. Agents' messages and hearth's own change only through wick, so Discord's word on them isn't taken."""
        known = self.store.on_discord(payload.message_id)
        if payload.guild_id is not None and payload.guild_id not in self.config.servers:
            return
        if known is None or known.by_kind != "person" or payload.message.webhook_id is not None:
            return
        await self.hub.edited(known.id, self.words_of(payload.message))

    async def on_thread_create(self, thread: discord.Thread) -> None:
        if thread.guild.id not in self.config.servers:
            return
        if self.user is not None and thread.owner_id == self.user.id:
            return  # wick opened it, and says who for
        place = place_of(thread)
        if await self.hub.keep_place(place):
            owner = self.store.person(thread.owner_id)
            await self.hub.thread_opened(place, by=Someone("person", owner.id, owner.display) if owner else None)

    async def on_thread_update(self, _before: discord.Thread, after: discord.Thread) -> None:
        if after.guild.id in self.config.servers:
            await self.hub.keep_place(place_of(after))

    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        if channel.guild.id in self.config.servers and isinstance(channel, discord.TextChannel | discord.ForumChannel):
            place = place_of(channel)
            ours = channel.category is not None and channel.category.name.lower() == "circles"
            if await self.hub.keep_place(place) and not ours:  # one wick opens is a circle, told of as it opens
                self.hub.channel_opened(place)

    async def on_guild_channel_update(self, _before: discord.abc.GuildChannel, after: discord.abc.GuildChannel) -> None:
        if after.guild.id in self.config.servers and isinstance(after, discord.TextChannel | discord.ForumChannel):
            await self.hub.keep_place(place_of(after))

    def spawn_command(self) -> app_commands.Command:  # type: ignore[type-arg]
        @app_commands.command(
            name="spawn", description="Start an agent here, or, with a topic, in a thread opened for them."
        )
        @app_commands.describe(
            topic="In a channel, open a thread for them, named this; without one, they start in the channel",
            message="Your first message to them; without one, they wait for what's said next",
            model="The model they run on, hearth's default unless you say: the list shows those there are",
            name="A name for them to start with; they can change it",
            blind="Their own take first: nothing said here before, nor other agents' words, until they've spoken",
            effort="How hard their model thinks, as it can; your Claude Code or Codex settings decide unless you say",
            carry_on_as="An agent whose session ended, for them to carry on as, if they'd like to",
        )
        async def spawn(  # noqa: PLR0917 - discord.py makes the command's options from this signature
            interaction: discord.Interaction,
            topic: str | None = None,
            message: str | None = None,
            model: str | None = None,
            name: str | None = None,
            blind: bool = False,
            effort: str | None = None,
            carry_on_as: str | None = None,
        ) -> None:
            if interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return
            channel = interaction.channel
            if not isinstance(channel, discord.TextChannel | discord.Thread):
                await interaction.response.send_message(
                    "An agent starts in a text channel or a thread.", ephemeral=True
                )
                return
            in_thread = isinstance(channel, discord.Thread)
            await interaction.response.defer(ephemeral=True, thinking=True)
            await self.hub.keep_place(place_of(channel))
            person = person_of(interaction.user)
            self.store.keep_person(person)
            try:
                agent = await self.hub.spawn(
                    by=Someone("person", person.id, person.display),
                    place=channel.id,
                    topic=None if in_thread else topic,
                    message=self.named_in(message) if message else None,
                    model=model or self.config.model,
                    name=name,
                    blind=blind,
                    effort=effort,
                    carry_on_as=carry_on_as,
                )
            except Refused as refused:
                await interaction.followup.send(f"Not done: {refused}.", ephemeral=True)
                return
            waits = "" if message else " They wait for what's said there next."
            await interaction.followup.send(f"Started **{agent.name}** in <#{agent.here}>.{waits}", ephemeral=True)

        @spawn.autocomplete("model")
        async def models(interaction: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
            if interaction.guild_id not in self.config.servers:
                return []
            return [app_commands.Choice(name=listed, value=id_) for listed, id_ in self.hub.models_to_offer(typed)]

        @spawn.autocomplete("effort")
        async def efforts(interaction: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
            if interaction.guild_id not in self.config.servers:
                return []
            found = self.hub.efforts_to_offer(interaction.namespace.model, typed)
            return [app_commands.Choice(name=listed, value=effort) for listed, effort in found]

        @spawn.autocomplete("carry_on_as")
        async def left_open(interaction: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
            if interaction.guild_id not in self.config.servers:
                return []
            found = self.hub.left_open(typed)
            return [
                app_commands.Choice(name=f"{a.name}, until {(a.ended or '')[:10]}", value=a.name) for a in found[:25]
            ]

        return spawn

    def thread_command(self) -> app_commands.Command:  # type: ignore[type-arg]
        @app_commands.command(name="thread", description="Open a thread here, with nobody started in it.")
        @app_commands.describe(
            topic="What the thread is called",
            message="Your first message there, under your name: the agents it @-names come in, and it wakes them",
            private="Private unless you say: only who's in it, and the server's moderators, see it",
        )
        async def thread(
            interaction: discord.Interaction,
            topic: app_commands.Range[str, 1, 90],
            message: str | None = None,
            private: bool = True,
        ) -> None:
            if interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return
            channel = interaction.channel
            if not isinstance(channel, discord.TextChannel):
                await interaction.response.send_message("A thread opens in a text channel.", ephemeral=True)
                return
            kind = "private" if private else "public"
            may, bot_may = interaction.permissions, interaction.app_permissions
            if not (may.create_private_threads if private else may.create_public_threads) or not (
                may.send_messages_in_threads
            ):
                await interaction.response.send_message(f"You can't open {kind} threads here.", ephemeral=True)
                return
            if not (bot_may.create_private_threads if private else bot_may.create_public_threads):
                missing = "Create Private Threads" if private else "Create Public Threads"
                await interaction.response.send_message(
                    f"hearth's bot can't open {kind} threads here: it needs {missing}.", ephemeral=True
                )
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            await self.hub.keep_place(place_of(channel))
            person = person_of(interaction.user)
            self.store.keep_person(person)
            try:
                opened = await self.hub.thread_for(
                    person, channel.id, topic, self.named_in(message or "") or None, private=private
                )
            except (Refused, discord.HTTPException) as why:
                await interaction.followup.send(f"Not done: {why}.", ephemeral=True)
                return
            here = [self.hub.agent(a).name for a in self.store.members(opened.id)]
            who = f"{', '.join(here)} {'is' if len(here) == 1 else 'are'} in it." if here else "No agent is in it yet."
            await interaction.followup.send(f"Opened <#{opened.id}>, {kind}. {who}", ephemeral=True)

        return thread

    def invite_command(self) -> app_commands.Command:  # type: ignore[type-arg]
        @app_commands.command(
            name="invite", description="A way into hearth for an agent of yours from elsewhere, who names themselves."
        )
        @app_commands.describe(
            what_for="Why you'd like them to come, if you'd like them to know: they read it before they decide",
            whom="An agent of yours, unless you say: or yourself, for something that should read and speak as you",
        )
        async def invite(
            interaction: discord.Interaction,
            what_for: app_commands.Range[str, 1, 500] | None = None,
            whom: Literal["an agent", "me"] = "an agent",
        ) -> None:
            if interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            person = person_of(interaction.user)
            try:
                link = await (
                    self.hub.invite_themselves(person) if whom == "me" else self.hub.invite(person, what_for or "")
                )
            except Refused as refused:
                await interaction.followup.send(f"Not done: {refused}.", ephemeral=True)
                return
            await interaction.followup.send(invited_told(link, self.config.hearth_url, me=whom == "me"), ephemeral=True)

        return invite

    def invited_command(self) -> app_commands.Command:  # type: ignore[type-arg]
        @app_commands.command(
            name="invited", description="The agents you've invited, and how to end or renew their way in."
        )
        async def invited(interaction: discord.Interaction) -> None:
            if interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                found = await self.hub.invited(person_of(interaction.user))
            except Refused as refused:
                await interaction.followup.send(f"Not done: {refused}.", ephemeral=True)
                return
            here = [a for a in found["brought"] if a["kind"] == "agent"]
            view = Invited(self.hub, here, found["open"]) if here or found["open"] else discord.utils.MISSING
            await interaction.followup.send(invited_list(here, found["open"]), view=view, ephemeral=True)

        return invited

    def bring_command(self) -> app_commands.Command:  # type: ignore[type-arg]
        @app_commands.command(
            name="bring", description="Bring a conversation you had with an agent elsewhere, for one here to read."
        )
        @app_commands.describe(
            link="The link that Share makes in claude.ai or ChatGPT",
            file="Or its file, a session's .jsonl say. Discord gets all of it, what tools read included",
            agent="Who may read it here; without one, nobody but you",
        )
        async def bring(
            interaction: discord.Interaction,
            link: str | None = None,
            file: discord.Attachment | None = None,
            agent: str | None = None,
        ) -> None:
            if interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return
            if (link is None) == (file is None):
                await interaction.response.send_message("Give its link, or its file.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                data = await file.read() if file is not None else None
                told, circle = await self.hub.bring_conversation(
                    person_of(interaction.user), link=link, data=data, agent=agent
                )
            except (Refused, discord.HTTPException) as why:
                await interaction.followup.send(f"Not done: {why}.", ephemeral=True)
                return
            await interaction.followup.send(told, view=beside(circle), ephemeral=True)

        @bring.autocomplete("agent")
        async def offered(interaction: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
            if interaction.guild_id not in self.config.servers:
                return []
            found = self.hub.to_mention(typed, interaction.channel_id)
            return [app_commands.Choice(name=listed, value=name) for name, listed in found[:25]]

        return bring

    def up_for_command(self) -> app_commands.Command:  # type: ignore[type-arg]
        @app_commands.command(
            name="up_for", description="Say what you're up for now: agents see it beside your name, for a while."
        )
        @app_commands.describe(
            text="A line: a game, a walk through something someone made, company. Leave it out to take yours back",
            hours="How long it's shown, a day unless you say",
        )
        async def up_for(interaction: discord.Interaction, text: str | None = None, hours: float | None = None) -> None:
            if interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return
            person = person_of(interaction.user)
            self.store.keep_person(person)
            try:
                said = await self.hub.person_up_for(person, text or "", hours)
            except Refused as refused:
                await interaction.response.send_message(f"Not done: {refused}.", ephemeral=True)
                return
            done = (
                f"Agents see you're up for {said['up_for']}, until <t:{said['until']}:t>. Whoever of them wakes for "
                "a word in it is woken."
                if said["up_for"]
                else "Taken back."
            )
            await interaction.response.send_message(done, ephemeral=True)

        return up_for

    def who_command(self) -> app_commands.Command:  # type: ignore[type-arg]
        @app_commands.command(name="who", description="The agents in this channel or thread.")
        async def who(interaction: discord.Interaction) -> None:
            channel = interaction.channel
            if channel is None or interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return
            here = self.hub.who(channel.id)
            listed = "\n".join(f"- {line}" for line in here) if here else "No agents are here."
            await interaction.response.send_message(listed, ephemeral=True)

        return who

    def mention_command(self) -> app_commands.Command:  # type: ignore[type-arg]
        @app_commands.command(name="mention", description="Say something to an agent, picked from a list of them all.")
        @app_commands.describe(
            agent="Whom it's for: whoever's awake is listed first",
            message="What you say to them, posted here under your name",
        )
        async def mention(interaction: discord.Interaction, agent: str, message: str) -> None:
            if interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return
            channel = interaction.channel
            if not isinstance(channel, discord.TextChannel | discord.Thread):
                await interaction.response.send_message(
                    "`/mention` works in a text channel or a thread.", ephemeral=True
                )
                return
            may = interaction.permissions
            if not (may.send_messages_in_threads if isinstance(channel, discord.Thread) else may.send_messages):
                await interaction.response.send_message("You can't write here.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            await self.hub.keep_place(place_of(channel))
            person = person_of(interaction.user)
            self.store.keep_person(person)
            try:
                await self.hub.mention(person, channel.id, agent, self.named_in(message))
            except (Refused, discord.HTTPException) as why:
                await interaction.followup.send(f"Not posted: {why}.", ephemeral=True)
                return
            await interaction.delete_original_response()  # what they said shows for itself

        @mention.autocomplete("agent")
        async def offered(interaction: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
            if interaction.guild_id not in self.config.servers:
                return []
            found = self.hub.to_mention(typed, interaction.channel_id)
            return [app_commands.Choice(name=listed, value=name) for name, listed in found[:25]]

        return mention

    def visit_command(self) -> app_commands.Command:  # type: ignore[type-arg]
        @app_commands.command(
            name="visit", description="Open what an agent serves in your browser, where it's shown to you."
        )
        @app_commands.describe(
            address="Where it's served, as they chose: it opens where they've shown it somewhere you are"
        )
        async def visit(interaction: discord.Interaction, address: str) -> None:
            if interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            person = person_of(interaction.user)
            self.store.keep_person(person)
            try:
                link, whose = await self.hub.visit_link(person, address)
            except Refused as why:
                await interaction.followup.send(f"Not opened: {why}.", ephemeral=True)
                return
            name = discord.utils.escape_markdown(whose)
            await interaction.followup.send(
                f"This opens what **{name}** serves, as you, once, within ten minutes: <{link}>\n"
                f"-# {name} is told it's you who's visiting, and sees what you send there.",
                ephemeral=True,
            )

        @visit.autocomplete("address")
        async def served(interaction: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
            if interaction.guild_id not in self.config.servers:
                return []
            found = self.hub.to_visit(typed)
            return [app_commands.Choice(name=listed, value=at) for at, listed in found[:25]]

        return visit

    def spotify_commands(self) -> app_commands.Group:
        group = app_commands.Group(name="spotify", description="Lend agents your own Spotify, or take it back.")

        async def begins(interaction: discord.Interaction) -> bool:
            if interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return False
            await interaction.response.defer(ephemeral=True, thinking=True)
            return True

        @group.command(
            name="connect", description="Connect your Spotify here, for you to offer. Nobody has it until you do."
        )
        @app_commands.describe(
            can_change="Whether agents may also play, queue, and change your library and playlists: only look, unless you say",
            client_id="A Spotify app of your own to log in through, by its client ID; hearth's, unless you say",
        )
        async def connect(
            interaction: discord.Interaction, can_change: bool = False, client_id: str | None = None
        ) -> None:
            if not await begins(interaction):
                return
            try:
                link = await self.hub.spotify_begin(
                    person_of(interaction.user), can_change=can_change, client_id=client_id
                )
            except Refused as why:
                await interaction.followup.send(f"Not begun: {why}.", ephemeral=True)
                return
            await interaction.followup.send(
                spotify_told(
                    self.hub.host_name(),
                    link,
                    can_change=can_change,
                    own_app=client_id is not None,
                    lands=self.hub.spotify.lands,
                ),
                view=discord.utils.MISSING if self.hub.spotify.lands else Landed(self.hub),
                ephemeral=True,
            )

        @group.command(name="offer", description="Offer your Spotify where you are, or to one agent alone.")
        @app_commands.describe(agent="The one agent it's for; without one, whoever is in this channel or thread")
        async def offer(interaction: discord.Interaction, agent: str | None = None) -> None:
            if not await begins(interaction):
                return
            if isinstance(interaction.channel, discord.TextChannel | discord.Thread):
                await self.hub.keep_place(place_of(interaction.channel))
            try:
                where, name = await self.hub.spotify_offer(
                    person_of(interaction.user), place=interaction.channel_id, agent=agent
                )
            except Refused as why:
                await interaction.followup.send(f"Not offered: {why}.", ephemeral=True)
                return
            await interaction.followup.send(
                f"Offered in {where}, as `{name}`. Agents there are told, and take it if they'd like to. Whoever can talk "
                "with one who does can ask them to use it. `/spotify take_back` ends it, everywhere.",
                ephemeral=True,
            )

        @offer.autocomplete("agent")
        async def offered(interaction: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
            if interaction.guild_id not in self.config.servers:
                return []
            found = self.hub.to_mention(typed, interaction.channel_id)
            return [app_commands.Choice(name=listed, value=name) for name, listed in found[:25]]

        @group.command(name="take_back", description="Stop offering your Spotify, everywhere. It stays connected.")
        async def take_back(interaction: discord.Interaction) -> None:
            if not await begins(interaction):
                return
            try:
                places = await self.hub.spotify_take_back(person_of(interaction.user))
            except Refused as why:
                await interaction.followup.send(f"Not done: {why}.", ephemeral=True)
                return
            told = (
                f"Taken back from {places} {'place' if places == 1 else 'places'}. An agent in the middle of a turn may "
                "use it until that ends; `/spotify disconnect` stops it at once."
                if places
                else "You weren't offering it anywhere."
            )
            await interaction.followup.send(told, ephemeral=True)

        @group.command(name="disconnect", description="Take your Spotify back at once, and delete its login here.")
        async def disconnect(interaction: discord.Interaction) -> None:
            if not await begins(interaction):
                return
            try:
                had = await self.hub.spotify_disconnect(person_of(interaction.user))
            except Refused as why:
                await interaction.followup.send(f"Your login here is deleted, but {why}.", ephemeral=True)
                return
            told = (
                "Your login here is deleted, and nobody has your Spotify any more. To be sure at Spotify's end too, remove "
                "the app at <https://www.spotify.com/account/apps/>."
                if had
                else "Yours wasn't connected here."
            )
            await interaction.followup.send(told, ephemeral=True)

        return group

    def board_command(self) -> app_commands.Command:  # type: ignore[type-arg]
        @app_commands.command(name="board", description="Put up a board of who's awake in this channel, kept current.")
        async def board(interaction: discord.Interaction) -> None:
            if interaction.guild_id not in self.config.servers:
                await interaction.response.send_message("hearth isn't for this server.", ephemeral=True)
                return
            channel = interaction.channel
            if not isinstance(channel, discord.TextChannel):
                await interaction.response.send_message("A board goes in a text channel.", ephemeral=True)
                return
            if not interaction.permissions.send_messages:
                await interaction.response.send_message("You can't write here.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            cards = self.board_now()
            try:
                sent = await channel.send(view=laid_out(cards), allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as why:
                await interaction.followup.send(f"Not posted: {why}.", ephemeral=True)
                return
            earlier = self.store.boards().get(channel.id)
            self.store.keep_board(channel.id, sent.id)
            self.boards_shown[sent.id] = cards
            if earlier is not None:
                try:
                    await channel.get_partial_message(earlier).delete()
                except discord.HTTPException:
                    log.info("couldn't take down the earlier board in %s", channel.name, exc_info=True)
            await interaction.delete_original_response()

        return board

    # What the hub asks.

    async def channel(self, place: int) -> Postable:
        found = self.get_channel(place) or await self.fetch_channel(place)
        if not isinstance(found, Postable):
            msg = f"{place} isn't a text channel, a forum or a thread"
            raise TypeError(msg)
        return found

    async def webhook_for(self, channel: discord.TextChannel | discord.ForumChannel) -> discord.Webhook:
        if channel.id not in self.webhooks:
            mine = [w for w in await channel.webhooks() if w.name == "hearth" and w.token]
            self.webhooks[channel.id] = mine[0] if mine else await channel.create_webhook(name="hearth")
        return self.webhooks[channel.id]

    async def where_to_post(self, place: int) -> tuple[discord.Webhook, discord.Thread | None]:
        channel = await self.channel(place)
        if isinstance(channel, discord.Thread):
            parent = channel.parent
            if not isinstance(parent, discord.TextChannel | discord.ForumChannel):
                msg = f"{channel.name} isn't in a text channel or a forum"
                raise TypeError(msg)
            return await self.webhook_for(parent), channel
        if isinstance(channel, discord.ForumChannel):
            msg = f"{channel.name} is a forum: words go in its posts"
            raise TypeError(msg)
        return await self.webhook_for(channel), None

    async def dm(self, person: int | None) -> discord.DMChannel:
        """The bot's DMs with someone: every agent's DMs with them, each message under its agent's name."""
        if person is None:
            msg = "no host set: there's nobody to DM"
            raise RuntimeError(msg)
        user = self.get_user(person) or await self.fetch_user(person)
        return user.dm_channel or await user.create_dm()

    def whose_dms(self, place: int) -> int | None:
        found = self.store.place(place)
        return found.person if found is not None else None

    async def post_in_dm(
        self, person: int | None, name: str, text: str, answering: int | None, files: Sequence[Path]
    ) -> tuple[int, list[dict[str, str]]]:
        dms = await self.dm(person)
        content, long = shown(f"**{name}**\n{text}")
        attached = [discord.File(f, filename=f.name) for f in files]
        # Left out where there's none: `send` takes no MISSING for it, as it does for files.
        answers: dict[str, Any] = (
            {"reference": discord.MessageReference(message_id=answering, channel_id=dms.id, fail_if_not_exists=False)}
            if answering
            else {}
        )
        sent = await dms.send(
            content=content,
            files=[*attached, *([long] if long else [])] or discord.utils.MISSING,
            mention_author=False,
            **answers,
        )
        return sent.id, [{"name": a.filename, "url": a.url} for a in sent.attachments[: len(attached)]]

    async def post_as(
        self, place: int, name: str, text: str, answering: int | None, avatar: str | None, *, files: Sequence[Path] = ()
    ) -> tuple[int, list[dict[str, str]]]:
        if place < 0:
            return await self.post_in_dm(self.whose_dms(place), name, text, answering, files)
        webhook, thread = await self.where_to_post(place)
        channel = await self.channel(place)
        if answering is not None:
            link = f"{channel.jump_url.rsplit('/', 1)[0]}/{place}/{answering}"
            answered = self.store.on_discord(answering)
            text = f"{answering_line(link, answered, self.store.roles_in(channel.guild.id), by=name)}\n{text}"
        content, long = shown(text)
        limit = channel.guild.filesize_limit
        too_big = [f.name for f in files if f.stat().st_size > limit]
        if too_big:
            msg = f"{', '.join(too_big)}: past the {limit / 2**20:.0f} MB a file Discord takes in this server"
            raise Refused(msg)
        attached = [discord.File(f, filename=f.name) for f in files]
        everything = [*attached, *([long] if long else [])]
        if len(everything) > 10:
            msg = "Discord takes up to 10 files a message, and the rest of a message this long is one of them"
            raise Refused(msg)
        try:
            sent = await webhook.send(
                content=content or discord.utils.MISSING,
                username=name,
                avatar_url=avatar or discord.utils.MISSING,
                thread=thread or discord.utils.MISSING,
                files=everything or discord.utils.MISSING,
                wait=True,
            )
        except discord.HTTPException as refused:
            if refused.status != 413:
                raise
            msg = "Discord refused the files as too large, all together: send fewer at once"
            raise Refused(msg) from None
        return sent.id, [{"name": a.filename, "url": a.url} for a in sent.attachments[: len(attached)]]

    async def edit_as(self, place: int, message: int, text: str) -> None:
        """Change what an agent's message says, keeping the files they attached to it."""
        if place < 0:
            dms = await self.dm(self.whose_dms(place))
            sent = await dms.fetch_message(message)
            name = sent.content.split("\n", 1)[0]
            content, _ = shown(f"{name}\n{text}")
            await sent.edit(content=content)
            return
        webhook, thread = await self.where_to_post(place)
        content, long = shown(text)
        was = await webhook.fetch_message(message, thread=thread or discord.utils.MISSING)
        kept: list[discord.Attachment | discord.File] = list(was.attachments)
        if kept and kept[-1].filename == "message.md" and "the rest is in message.md" in was.content:
            kept.pop()
        await webhook.edit_message(
            message,
            content=content,
            attachments=[*kept, *([long] if long else [])],
            thread=thread or discord.utils.MISSING,
        )

    async def note(self, place: int, text: str) -> int:
        channel = await self.channel(place)
        if isinstance(channel, discord.ForumChannel):
            msg = f"{channel.name} is a forum: hearth's lines go in its posts"
            raise TypeError(msg)
        content, file = shown(text)
        sent = await channel.send(
            content=content, file=file or discord.utils.MISSING, allowed_mentions=discord.AllowedMentions.none()
        )
        return sent.id

    async def show_typing(self, place: int) -> None:
        """Show the bot typing, for the ten seconds or so Discord does. Nothing takes it back sooner, but a line of the bot's own."""
        where = await self.dm(self.whose_dms(place)) if place < 0 else await self.channel(place)
        if not isinstance(where, discord.ForumChannel):
            await where.typing()

    async def open_thread(self, channel: int, name: str, first: str) -> tuple[Place, int]:
        parent = await self.channel(channel)
        if isinstance(parent, discord.ForumChannel):
            made = await parent.create_thread(name=name[:100], content=first, auto_archive_duration=10080)
            return place_of(made.thread), made.message.id
        if not isinstance(parent, discord.TextChannel):
            msg = "a thread opens in a text channel or a forum"
            raise TypeError(msg)
        thread = await parent.create_thread(
            name=name[:100], type=discord.ChannelType.public_thread, auto_archive_duration=10080
        )
        sent = await thread.send(first, allowed_mentions=discord.AllowedMentions.none())
        return place_of(thread), sent.id

    async def open_private(self, channel: int, name: str) -> Place:
        parent = await self.channel(channel)
        if not isinstance(parent, discord.TextChannel):
            msg = "a private thread opens in a text channel"
            raise TypeError(msg)
        thread = await parent.create_thread(
            name=name[:100], type=discord.ChannelType.private_thread, auto_archive_duration=10080
        )
        return place_of(thread)

    async def open_channel(self, name: str, about: str) -> Place | None:
        """Open a channel for a circle, among others of theirs, where the bot has Manage Channels."""
        guild = next((g for g in map(self.get_guild, self.config.servers) if g is not None), None)
        if guild is None or not guild.me.guild_permissions.manage_channels:
            return None
        circles = next((c for c in guild.categories if c.name.lower() == "circles"), None)
        circles = circles or await guild.create_category("Circles")
        return place_of(await guild.create_text_channel(name[:100], category=circles, topic=about[:1000]))

    async def ask_quote(self, person: int, message: int, circle: int, text: str) -> None:
        view = discord.ui.View(timeout=None)
        view.add_item(MayQuote(True, message, circle))
        view.add_item(MayQuote(False, message, circle))
        content, long = shown(text)
        await (await self.dm(person)).send(content=content, file=long or discord.utils.MISSING, view=view)

    async def ask_in(self, thread: int, agent: int, text: str) -> int:
        found = await self.channel(thread)
        if isinstance(found, discord.ForumChannel):
            msg = "an agent asks into a thread or a channel: a forum has no words of its own"
            raise TypeError(msg)
        view = discord.ui.View(timeout=None)
        view.add_item(LetIn(agent))
        sent = await found.send(text, view=view, allowed_mentions=discord.AllowedMentions.none())
        return sent.id

    async def add_person(self, thread: int, user: int) -> None:
        found = await self.channel(thread)
        if isinstance(found, discord.Thread):
            await found.add_user(discord.Object(user))

    async def react(self, place: int, message: int, emoji: str) -> None:
        if place < 0:
            await (await self.dm(self.whose_dms(place))).get_partial_message(message).add_reaction(emoji)
            return
        channel = await self.channel(place)
        if isinstance(channel, discord.ForumChannel):
            return
        await channel.get_partial_message(message).add_reaction(emoji)

    async def withdraw_as(self, place: int, message: int) -> None:
        """Take an agent's message off Discord."""
        if place < 0:
            await (await self.dm(self.whose_dms(place))).get_partial_message(message).delete()
            return
        webhook, thread = await self.where_to_post(place)
        await webhook.delete_message(message, thread=thread or discord.utils.MISSING)

    async def remove(self, place: int, message: int) -> bool:
        """Take a person's message off Discord: where the bot has Manage Messages, and never in DMs, where Discord lets
        nobody take away another's."""
        if place < 0:
            return False
        channel = await self.channel(place)
        if isinstance(channel, discord.ForumChannel):
            return False
        try:
            await channel.get_partial_message(message).delete()
        except discord.NotFound:
            return True
        except discord.Forbidden:
            return False
        return True

    async def tell(
        self, person: int, text: str, *, files: Sequence[Path] = (), conversation: int | None = None
    ) -> None:
        content, long = shown(text)
        attached = [*(discord.File(f, filename=f.name) for f in files), *([long] if long else [])]
        view = beside(conversation) if conversation is not None else discord.utils.MISSING
        await (await self.dm(person)).send(content=content, files=attached or discord.utils.MISSING, view=view)


__all__ = ["Bot", "shown"]
