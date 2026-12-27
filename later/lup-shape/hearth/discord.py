"""Discord: the bot's connection, the people there, everything said, who's in each place, and what agents do there.

The bot stays connected for as long as hearth runs, through discord.py. It
connects again whenever the connection drops or hearth restarts, and brings in
what was said meanwhile, once.

**What's said is kept as it was written** (`said`), whatever Discord shows of
it:

- a message longer than Discord takes, 2,000 characters, shows there as its
  opening and a file holding all of it, and is kept whole;
- an edit keeps what it replaced, and whoever it reached is told once.

Agents read from what's kept, never from Discord's API, so what they read is
what was said.

**People are parties** (`Person`). What someone writes is by them, so an agent
can wait for them by name, or quiet them. The operator's own account, once
they've said which it is, writes as the operator.

**A place** is a channel, a thread or a DM. An agent is in:

- any channel they `join`, until they `leave` it;
- their own thread (`hearth.threads`);
- any thread someone in it brings them into (`bring_in`). Nobody joins a
  thread by themselves.

A message reaches every agent in its place, and any agent it names or
answers, wherever they are. What wakes them, and when, is theirs: lup's
`wait_inbox`, `quiet` and `debounce`.

**Reading and writing.** An agent reads any channel and public thread, and the
private threads and DMs they're in. They write only where they are, under
their own name and picture, through a webhook of the channel, never as the
bot.

Discord brings what people do there into lup, each call by whoever Discord
says did it: `heard`, `edited`, and `commanded` for `/spawn`. Only what's done
in the servers hearth is for reaches anyone.

The bot's token is a secret, held only by `connect` and `api`. Building hearth
never reaches the live Discord: scenarios run against `MadeUpDiscord`.
"""

from collections.abc import AsyncIterator, Mapping, Sequence, Set
from datetime import datetime
from typing import Literal

import lup
from lup.profiles import ProfileName
from lup.talk.items import Items
from lup.talk.parties import Name
from lup.tools import Tools
from lup.troubles import Started

type ServerId = int
"""A server, by Discord's id for it."""

type ChannelId = int
"""A channel, a thread or a DM, by Discord's id for it: Discord counts all three as channels."""

type MessageId = int
"""A message, by Discord's id for it."""

type UserId = int
"""Someone's account on Discord, by its id."""

type PlaceKind = Literal["channel", "forum", "thread", "private thread", "dm"]
"""What kind of place Discord says it is."""


@lup.think(
    "Is the operator's own Discord account lup's operator, so what they write there is by `operator`?",
    why="lup waits for the operator in every wait, and sends them friction and how it felt. Written as a `Person`, they'd be one voice among the rest.",
    options={
        "the operator": "`operator_account` names it, and what it writes is by the operator. Cost: their message in a channel ends any wait of every agent in it.",
        "a person": "They write as a `Person` like anyone. Cost: an agent can't tell the operator's words on Discord from anyone else's by who wrote them.",
    },
    lean="the operator",
)
@lup.think(
    "Someone's Discord username is the handle of an agent here too. How does an agent tell them apart?",
    why='A person goes by their username, so an agent can write `wait_for: "ana"`.',
    lean="Only where they collide, the person goes by `ana (Discord)`.",
)
class Discord(lup.Module):
    """The bot's connection, the people there, everything said, who's in each place, and agents' tools there."""

    post = lup.requires(Items.post)

    class Person(lup.Party):
        """Someone on Discord, as what they write is by them."""

        id: UserId
        username: str
        """Their name on Discord, which nobody else has: `ana`."""
        display_name: str
        """The name they show, which anyone can pick and two people can share: `Ana 🌻`."""

        @property
        def goes_by(self) -> str:
            """Their username."""
            return self.username

    servers: Set[ServerId] = lup.Setting(set())
    """The servers hearth is for: the operator's to set. Until they do, none, so nothing reaches any agent."""

    operator_account: UserId | None = lup.Setting(None)
    """The operator's own account on Discord, whose words are by the operator."""

    class Place(lup.Model):
        """A channel, a thread or a DM, as Discord shows it."""

        id: ChannelId
        name: str
        kind: PlaceKind
        server: ServerId | None = None
        """None for a DM."""
        within: ChannelId | None = None
        """The channel a thread is in."""

    places: Mapping[ChannelId, Place] = lup.Stored()
    """Every place of the servers hearth is for, and every DM with the bot, as Discord last said."""

    class Attachment(lup.Model):
        """A file on a message: its name, and where it's fetched from."""

        name: str
        url: str

    class Message(lup.Model):
        """A message, as it was written: where, by whom, when, all its words, what it answers, its files, and what it said before each edit."""

        id: MessageId
        place: ChannelId
        by: Discord.Person | lup.Operator | lup.Agent
        at: datetime
        """Discord's, in the machine's timezone with its offset: `2026-12-24T18:02:00+01:00`."""
        text: str
        """All of it, whatever Discord shows of a long one."""
        answering: MessageId | None = None
        attachments: Sequence[Discord.Attachment] = ()
        was: Sequence[str] = ()
        """What it said before each edit, oldest first."""

    said: Mapping[MessageId, Message] = lup.Stored()
    """Every message said where hearth is, kept as it was written."""

    members: Mapping[ChannelId, Set[lup.Agent]] = lup.Stored()
    """The agents in each place: a channel they joined, their own thread, or a thread they were brought into."""

    class Reached(lup.Model):
        """Carried by an item: a message on Discord reaching an agent, and where it was said."""

        message: Discord.Message
        place: Discord.Place

    class Requesting(lup.Model):
        """A request to Discord's API as the bot: its method, its route, `/channels/{id}/pins` say, and its JSON body."""

        method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
        route: str
        body: str | None = None

    class Responded(lup.Model):
        """Discord's answer: its status and its JSON body."""

        status: int
        body: str

    @lup.deferred
    @lup.service
    @staticmethod
    async def api(
        requesting: Discord.Requesting, discord: lup.Secret
    ) -> Discord.Responded:
        """Make a request to Discord's API as the bot, with its token, and return Discord's answer as it gives it, waiting out a rate limit first. Every request hearth's own code makes to Discord goes through here."""
        ...

    @lup.deferred
    @lup.on(lup.Starting)
    @lup.service
    @staticmethod
    async def connect(
        discord: lup.Secret, starting: lup.Starting
    ) -> AsyncIterator[None]:
        """Stay connected as the bot, through discord.py with its token, for as long as hearth runs, connecting again whenever the connection drops.

        On connecting:

        - register `/spawn` with Discord;
        - say every place there is (`placed`);
        - bring in everything said since the last message kept (`heard`).

        Then bring in each message, edit, command and new place as it comes,
        by whoever Discord says made it. A message an agent sent through a
        webhook comes back here too, and is kept once.
        """
        ...

    @lup.deferred
    @lup.request
    async def placed(self, place: Discord.Place) -> None:
        """Keep a place as Discord says it is now: a thread opened, say, or a channel renamed."""
        ...

    @lup.deferred
    @lup.request
    async def heard(
        self, call: lup.Call[Discord.Person | lup.Operator], message: Discord.Message
    ) -> None:
        """Keep a message someone wrote, and bring it to every agent in its place and every agent it names or answers, as an item by them carrying `Reached`. Refused outside the servers hearth is for, and DMs with the bot."""
        ...

    class Editing(lup.Model):
        """A message as it says now, after an edit."""

        message: MessageId
        text: str

    @lup.deferred
    @lup.request
    async def edited(
        self, call: lup.Call[Discord.Person | lup.Operator], editing: Discord.Editing
    ) -> None:
        """Keep what a message says now, beside what it said, and tell every agent it reached that it changed, once."""
        ...

    class Spawning(lup.Model):
        """`/spawn`, used in a place: what it says to whoever comes, and the lup profile they run on, the default where none is given."""

        place: ChannelId
        brief: str
        profile: ProfileName | None = None

    class Commanded(lup.Event):
        """Someone used `/spawn` in a place. Discord announces it, by them, and `Threads` starts the agent."""

        place: Discord.Place
        brief: str
        profile: ProfileName | None = None

    @lup.deferred
    @lup.request
    async def commanded(
        self,
        call: lup.Call[Discord.Person | lup.Operator],
        spawning: Discord.Spawning,
    ) -> None:
        """Announce that the caller used `/spawn` (`Commanded`), and answer them on Discord, seen only by them. Refused outside the servers hearth is for."""
        ...

    class Writing(lup.Model):
        """Words for a place, answering a message or not."""

        to: ChannelId
        text: str
        answering: MessageId | None = None

    @lup.deferred
    @lup.request
    async def write(
        self, call: lup.Call[lup.Agent | lup.Lup], writing: Discord.Writing
    ) -> Discord.Message:
        """Write in a place and keep it whole: an agent's words under their own name and picture, through a webhook of the channel, and lup's as the bot. Past 2,000 characters, Discord shows its opening and a file holding all of it."""
        ...

    class Opening(lup.Model):
        """A thread to open in a channel, its name, and whom to bring in: agents and people, by the names they go by."""

        within: ChannelId
        name: str
        bringing: Set[Name] = set()

    @lup.deferred
    @lup.request
    async def open_thread(self, opening: Discord.Opening) -> Discord.Place:
        """Open a public thread in a channel, as the bot, keep it among the places, and bring in whoever it names."""
        ...

    class Entering(lup.Model):
        """An agent coming to be in a place, or no longer."""

        agent: lup.Agent
        place: ChannelId
        is_in: bool

    @lup.deferred
    @lup.request
    async def enter(self, entering: Discord.Entering) -> None:
        """Have an agent be in a place from now on, or no longer, whatever kind of place it is."""
        ...

    class HandingOver(lup.Model):
        """An agent whose places go to another."""

        given_by: lup.Agent
        to: lup.Agent

    @lup.deferred
    @lup.request
    async def hand_over(self, handing: Discord.HandingOver) -> None:
        """Have the successor in every place their predecessor was in, and the predecessor in none."""
        ...

    class Looked(lup.Model):
        """Every place, and who's in each: the agents in it, and whether you are."""

        class Seen(lup.Model):
            """A place, the agents in it, and whether you're among them."""

            place: Discord.Place
            agents: Set[lup.Agent]
            yours: bool

        places: Sequence[Seen]

    @lup.deferred
    @Tools.tool
    async def look(self, call: lup.Call[lup.Agent]) -> Discord.Looked:
        """See the channels and threads here, which agents are in each, and which you're in."""
        ...

    class Reading(lup.Model):
        """Which messages of a place to read: before or after one, and how many, 50 where `last` isn't given."""

        place: ChannelId
        before: MessageId | None = None
        after: MessageId | None = None
        last: int | None = None

    class Read(lup.Model):
        """Messages of a place, oldest first, each whole."""

        messages: Sequence[Discord.Message]

    @lup.deferred
    @Tools.tool
    async def read(
        self, call: lup.Call[lup.Agent], reading: Discord.Reading
    ) -> Discord.Read:
        """Read a place, back as far as you like, each message whole as it was written. Any channel or public thread; private threads and DMs you're in."""
        ...

    @lup.deferred
    @Tools.tool
    async def send(
        self, call: lup.Call[lup.Agent], writing: Discord.Writing
    ) -> Discord.Message:
        """Write in a place you're in, under your own name, answering a message or not. Any length: what Discord can't show at once goes in a file beside it, and everyone here reads it whole."""
        ...

    class Reacting(lup.Model):
        """A reaction to a message, by its emoji."""

        message: MessageId
        emoji: str

    @lup.deferred
    @Tools.tool
    async def react(
        self, call: lup.Call[lup.Agent], reacting: Discord.Reacting
    ) -> None:
        """React to a message in a place you're in: a word nobody has to answer."""
        ...

    @lup.deferred
    @Tools.tool
    async def edit(self, call: lup.Call[lup.Agent], editing: Discord.Editing) -> None:
        """Change what a message of yours says. What it said before is kept, and whoever it reached is told."""
        ...

    class Choosing(lup.Model):
        """A place, by its id."""

        place: ChannelId

    @lup.deferred
    @Tools.tool
    async def join(self, call: lup.Call[lup.Agent], choosing: Discord.Choosing) -> None:
        """Be in a channel: everything said there reaches you from now on, until you `leave` it. A thread you come into by being brought in."""
        ...

    @lup.deferred
    @Tools.tool
    async def leave(
        self, call: lup.Call[lup.Agent], choosing: Discord.Choosing
    ) -> None:
        """Stop being in a channel or a thread: nothing said there reaches you any more, but what names or answers you, and you can still read it. Your own thread you leave by handing off or ending."""
        ...

    @lup.deferred
    @Tools.tool
    async def start_thread(
        self, call: lup.Call[lup.Agent], opening: Discord.Opening
    ) -> Discord.Place:
        """Open a thread in a channel you're in, and bring in whoever you like. You're in it from the start."""
        ...

    class Bringing(lup.Model):
        """Someone to bring into a thread you're in, an agent or a person, by the name they go by."""

        thread: ChannelId
        who: Name

    @lup.deferred
    @Tools.tool
    async def bring_in(
        self, call: lup.Call[lup.Agent], bringing: Discord.Bringing
    ) -> None:
        """Bring an agent or a person into a thread you're in. It's how anyone comes into a thread: nobody joins one by themselves."""
        ...

    @lup.deferred
    @lup.invariant
    def every_message_reaches_each_agent_it_should_once(self) -> bool:
        """Once lup is at rest, every message kept has reached every agent in its place as it was said, and every agent it names or answers, exactly once each, and nobody else."""
        ...

    @lup.deferred
    @lup.invariant
    def what_is_kept_is_what_was_written(self) -> bool:
        """Every message kept holds all of its words as written, whatever Discord shows of it, and every edit keeps what it replaced."""
        ...

    @lup.deferred
    @lup.invariant
    def an_agent_writes_only_where_they_are(self) -> bool:
        """Every message an agent wrote is in a place they were in as they wrote it, under their own name."""
        ...

    @lup.deferred
    @lup.invariant
    def nobody_joins_a_thread_by_themselves(self) -> bool:
        """Every agent in a thread started there, opened it, or was brought in by someone in it."""
        ...

    @lup.deferred
    @lup.invariant
    def nothing_from_elsewhere_reaches_an_agent(self) -> bool:
        """No message from a server hearth isn't for reaches an agent or starts one."""
        ...

    @lup.deferred
    @lup.invariant
    def no_agent_reads_a_rate_limit(self) -> bool:
        """No tool of an agent returns Discord's refusal for a rate limit: each waits it out and carries on."""
        ...

    @lup.deferred
    @lup.trouble
    async def the_connection_drops(self, started: Started) -> None:
        """The bot's connection drops, and every try to connect again fails for ten minutes: once it's back, what was said meanwhile reaches its agents, once."""
        ...

    @lup.deferred
    @lup.trouble
    async def discord_limits_the_bots_rate(self, started: Started) -> None:
        """Discord refuses every request from the bot for a minute, as it does past a rate limit: each waits it out and carries on, and no agent reads the refusal."""
        ...
