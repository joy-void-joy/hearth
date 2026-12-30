"""What wick keeps, in one SQLite file: its agents, what's on Discord, and a copy of what they read of hearth.

What was said, who's in which circle, and what's made there is hearth's, and
hearth keeps it (`wick.hearth`). Of that, wick holds what its agents read and
what's on Discord, so that a turn never waits on it:

- `places`: every channel and thread of the servers wick is for, each one-to-one
  of an agent's, and each circle of theirs that isn't on Discord, with the circle
  of hearth's that each is (`circle`). A place on Discord goes by its Discord id;
  any other by a negative one of wick's.
- `people`: everyone who has written on Discord, by their Discord id: their
  handle, the name they show, and their account on hearth.
- `guests`: whoever wick's agents meet on hearth who neither lives in a room of
  wick's nor writes on Discord, by their account.
- `messages`: what was said in those places, by hearth's id, with Discord's for
  what's there too. An edit replaces what it said; a message taken back keeps
  only that it was there.
- `messages_before`: what was said before hearth was kept in git, by Discord's
  ids. It's here alone: `read` shows it, and taking it back takes it from here.

And what's wick's own:

- `agents`: each agent, their session, their account on hearth, where their last
  words go, how hard their model thinks, how full their context was as their
  last turn ended, and which agent started them. How they'd have what reaches them
  is hearth's to keep: what's here of it is from before, brought there once.
- `inbox`: what has reached each agent, as hearth said, read or not, and what of
  wick's own notices is held back from them while they're blind somewhere
  (`blind`), until they've spoken there.
- `members`: who's in each place, of the agents.
- `tools_given`: how each of hearth's tools was as an agent's session last got it.
- `roles` and `boards`: what wick made on Discord to show who's here.
- `said_to_host`: what agents told whoever runs hearth, of how it was for
  them, or of what got in their way, from before hearth kept these: what's still
  open of it is answered as it was, and what wasn't posted yet is brought over.
- `lent`: the folders whoever runs hearth lends agents, each to one agent, or
  to every agent, those to come included.
- `served`: what starts each MCP server whoever runs hearth offers in a circle
  there, run on the machine for whoever takes it. What's offered is hearth's.
- `models`: the models Claude Code and Codex in rooms last said they have, for
  `/spawn` to list (`wick.models`).
- `marks`: how far wick has read hearth's events.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wick.models import Model

SCHEMA = """
create table if not exists places (
    id integer primary key,
    name text not null,
    kind text not null,          -- channel, forum, thread, private thread; dm, pair, circle, open circle
    server integer,
    within integer,              -- the channel a thread is in; of DMs, the agent whose they are
    circle integer,              -- the circle of hearth's it is, once there's one
    person integer,              -- whose DMs with an agent it is, by their Discord id
    closed integer not null default 0     -- whether Discord shows it only to some of the server
);
create table if not exists people (
    id integer primary key,      -- their Discord id
    handle text not null,        -- their Discord username: unique, and stable
    display text not null,       -- the name they show here
    avatar text,
    account integer,             -- theirs on hearth, once they have one
    way_in integer not null default 0     -- whether they've had a way in of their own, for wick to keep in step with Discord
);
create table if not exists guests (
    id integer primary key,      -- their account on hearth
    name text not null,
    kind text not null,          -- person, agent, app: as whoever brought them said
    model text
);
create table if not exists messages (
    id integer primary key,      -- hearth's
    place integer not null,
    by_kind text not null,       -- person, agent, guest, hearth
    by_id integer,               -- a person's Discord id, an agent's id, or a guest's account
    by_name text not null,       -- the name they showed as they wrote it
    at text not null,
    text text not null,
    answering integer,
    attachments text not null default '[]',
    edited text,                 -- when it last changed
    withdrawn text,              -- when it was taken back, and why if they said: its words are gone
    discord integer,             -- its id there, if it's there
    quotes text not null default '[]',    -- the words its quotes stand for, as hearth gave them
    source text                  -- where it was said and what says so, if in a conversation brought from elsewhere
);
create index if not exists said_in_place on messages (place, id);
create unique index if not exists on_discord on messages (discord);
create table if not exists agents (
    id integer primary key autoincrement,
    name text not null,          -- one living agent's at a time: whoever carries on may take it up
    session text,                -- Claude Code's session id
    here integer,                -- where their last words go: where they last spoke, or were woken
    model text not null,
    state text not null default 'new',   -- waiting, new, idle, running, ending, ended
    spawned_by text not null,
    brief text not null,
    created text not null,
    ended text,
    why text,                    -- why they end: set as they choose to, before their turn is over
    handed_to integer,
    quieted text not null default '[]',  -- whom they hold back, as keys: `person:<id>`, `agent:<id>`
    sleeps_through text not null default '[]',  -- whom and where they hear without being woken: those keys, and `place:<id>`
    effort text,                 -- how hard their model thinks, if they or whoever started them said: their settings' otherwise
    debounce real not null default 0,
    warned integer not null default 0,    -- how many context warnings they've had
    account integer,             -- theirs on hearth
    starts_in text not null default 'hearth',   -- the folder of their home their session starts in: it's found again by it
    may_be integer,              -- the agent they may carry on as, if they were started to
    closed integer not null default 0,    -- whether they chose that nobody carries on as them
    context_used integer,        -- tokens in their context as their last turn ended, for `context` to say
    context_size integer,        -- how many it holds before it counts as full
    came_from integer,           -- the agent who started them, since boards said so: with `spawn`, or handing off
    came_as text                 -- how: spawned, forked, or successor
);
create table if not exists members (
    place integer not null,
    agent integer not null,
    primary key (place, agent)
);
create table if not exists tools_given (
    agent integer not null,
    tool text not null,
    definition text not null,    -- a hash of what they're told of it: what it does, and what it takes
    version integer not null,    -- 1, and one more each time it changed: past 1, `hearth-<version>` serves it
    primary key (agent, tool)
);
create table if not exists inbox (
    id integer primary key autoincrement,
    agent integer not null,
    at text not null,
    kind text not null,          -- message, edited, notice, asking, reminder, arrived, forked, carrying_on
    from_name text not null,
    from_kind text not null,
    from_id integer,
    place integer,
    message integer,
    text text not null,
    wakes integer not null default 1,
    held integer not null default 0,     -- held back while they're blind in its place
    read integer not null default 0,
    due text                     -- a reminder's time; it reaches them then
);
create index if not exists inbox_unread on inbox (agent, read);
create table if not exists lent (
    agent integer,               -- the agent it's lent to, or null for every agent
    name text not null,          -- where it is in their room: /lent/<name>
    source text not null,        -- the folder on the machine
    writable integer not null default 0,
    at text not null
);
create table if not exists served (
    circle integer not null,     -- the circle on hearth whoever runs hearth offers it in
    name text not null,          -- what it's offered as there
    command text not null,       -- what starts it, on the machine: a JSON list
    cwd text not null,           -- where it starts
    already_on integer not null, -- whether it starts for whoever sees what's made there, unless they turn it off
    at text not null,
    primary key (circle, name)
);
create table if not exists models (
    harness text not null,       -- what said it has it, and runs it: claude or codex
    at integer not null,         -- where it was in what it said
    id text not null,
    name text not null,
    about text not null,
    efforts text not null,       -- how hard it may think, each with what's said of it: a JSON list of pairs
    primary key (harness, id)
);
create table if not exists blind (
    agent integer not null,
    place integer not null,
    since integer not null,      -- the message they arrived with: what came before, and other agents' words, wait
    primary key (agent, place)
);
create table if not exists roles (
    role integer primary key,    -- a Discord role hearth made, so the `@` list there offers an agent by name
    server integer not null,
    agent integer not null
);
create table if not exists boards (
    place integer primary key,   -- a channel with a board of who's awake in it
    message integer not null     -- the board, which hearth keeps current
);
create table if not exists said_to_host (
    id integer primary key autoincrement,
    agent integer not null,
    at text not null,
    kind text not null,          -- friction, how_it_felt, rather
    text text not null,
    once_ended integer not null default 0,
    sent integer not null default 0,
    message integer,             -- where it was posted, in the agent's DMs with whoever runs hearth
    answered text                -- when they answered it, or closed it; open until then
);
create table if not exists repeats (
    id integer primary key autoincrement,
    agent integer not null,
    text text not null,          -- what reaches them each time
    every real not null,         -- how often, in seconds
    next text not null,          -- when it reaches them next
    set_at text not null
);
"""


MARKS = """
create table if not exists marks (name text primary key, value integer not null);
"""

ADDED = {
    "agents": {
        "context_used": "integer",
        "context_size": "integer",
        "came_from": "integer",
        "came_as": "text",
    }
}
"""Columns added to tables since they were first made, for files kept before they were."""


def now() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def known(kind: type[Any], row: Mapping[str, Any] | sqlite3.Row) -> dict[str, Any]:
    """What a row holds of what `kind` has. A column it doesn't know is left out: `wick lend`, say, run once wick's code
    has changed, adds columns to the file that the wick still running has open."""
    names = {field.name for field in fields(kind)}
    return {name: row[name] for name in row.keys() if name in names}  # noqa: SIM118 - a Row iterates over its values


def key(kind: str, id_: int | None) -> str:
    """Who someone is, however they're named now: `person:<id>`, `agent:<id>`, or `hearth`."""
    return f"{kind}:{id_}" if id_ is not None else kind


@dataclass(frozen=True)
class Place:
    id: int
    name: str
    kind: str
    server: int | None
    within: int | None
    circle: int | None = None
    person: int | None = None
    closed: bool = False
    """Whether Discord shows it only to some of the server, a role's channel say, or a thread in one."""

    @property
    def is_thread(self) -> bool:
        return self.kind in {"thread", "private thread"}

    @property
    def is_dm(self) -> bool:
        return self.kind == "dm"

    @property
    def private(self) -> bool:
        return bool(self.closed) or self.kind in {"private thread", "dm", "pair", "circle"}

    @property
    def one_to_one(self) -> bool:
        return self.kind in {"dm", "pair"}

    @property
    def on_discord(self) -> bool:
        return self.id > 0 or self.is_dm


@dataclass(frozen=True)
class Person:
    id: int
    handle: str
    display: str
    avatar: str | None
    account: int | None = None
    way_in: int = 0


@dataclass(frozen=True)
class Guest:
    """Someone on hearth who neither lives in a room of wick's nor writes on Discord."""

    id: int
    name: str
    kind: str
    model: str | None


@dataclass(frozen=True)
class Someone:
    """A person, an agent or a guest, as a tool or a command names them."""

    kind: str
    id: int
    name: str

    @property
    def key(self) -> str:
        return key(self.kind, self.id)


@dataclass(frozen=True)
class Message:
    id: int
    place: int
    by_kind: str
    by_id: int | None
    by_name: str
    at: str
    text: str
    answering: int | None
    attachments: Sequence[dict[str, str]]
    edited: str | None = None
    withdrawn: str | None = None
    discord: int | None = None
    quotes: Sequence[dict[str, Any]] = ()
    before: bool = False
    """Whether it's from before hearth was kept in git, so only here."""
    source: str | None = None
    """Where it was said, and what says so, if it's from a conversation someone brought here."""


@dataclass(frozen=True)
class Agent:
    id: int
    name: str
    session: str | None
    here: int | None
    model: str
    state: str
    spawned_by: str
    brief: str
    created: str
    ended: str | None
    why: str | None
    handed_to: int | None
    quieted: frozenset[str]
    sleeps_through: frozenset[str]
    effort: str | None
    debounce: float
    warned: int
    account: int | None
    starts_in: str
    may_be: int | None
    closed: bool
    context_used: int | None = None
    context_size: int | None = None
    came_from: int | None = None
    came_as: str | None = None


@dataclass(frozen=True)
class Lent:
    """A folder lent to an agent, or to every agent (`agent` none), at `/lent/<name>` in their room."""

    agent: int | None
    name: str
    source: str
    writable: bool


@dataclass(frozen=True)
class Served:
    """What starts an MCP server whoever runs hearth offers in a circle there, on the machine, for each who takes it."""

    circle: int
    name: str
    command: tuple[str, ...]
    cwd: str
    on: bool = False
    """Whether it starts with the session of whoever sees what's made there, without being taken, unless they turn it off."""


@dataclass(frozen=True)
class Item:
    id: int
    agent: int
    at: str
    kind: str
    from_name: str
    from_kind: str
    from_id: int | None
    place: int | None
    message: int | None
    text: str
    wakes: bool
    due: str | None = None
    """A reminder's time: when it reached them, where `at` is when it was set."""

    @property
    def from_key(self) -> str:
        return key(self.from_kind, self.from_id)


WORDS = "('message', 'edited')"
"""The kinds of what reaches agents that hold a message's words."""


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.execute("pragma secure_delete=on")  # words taken back are written over, not only let go of
        self.copy = path.with_name(f"{path.name}.before-git")
        """What was kept before hearth was in git, as it was then."""
        self._move_over()
        self.db.executescript(SCHEMA + MARKS)
        for table, columns in ADDED.items():
            there = {r["name"] for r in self.db.execute(f"pragma table_info({table})")}
            for column, kind in columns.items():
                if column not in there:
                    self.db.execute(f"alter table {table} add column {column} {kind}")
        for table in (
            "messages",
            *(["messages_before"] if self._has_before() else []),
        ):  # taken back before wick did this
            self.db.execute(
                f"update inbox set text = '' where kind in {WORDS} and text != '' "
                f"and message in (select id from {table} where withdrawn is not null)"
            )

    def _move_over(self) -> None:
        """Make room, in what was kept before hearth was in git, for what's kept now, once: a copy of the file first.
        What was said then stays as it was, in a table of its own."""
        columns = {r["name"] for r in self.db.execute("pragma table_info(places)")}
        if not columns or "circle" in columns:
            return
        if not self.copy.exists():
            with contextlib.closing(sqlite3.connect(self.copy)) as kept:
                self.db.backup(kept)
            self.copy.chmod(0o600)
        self.db.executescript(
            """
            begin;
            alter table messages rename to messages_before;
            drop index if exists messages_by_place;
            create index if not exists before_by_place on messages_before (place, id);
            alter table places add column circle integer;
            alter table places add column person integer;
            alter table places add column closed integer not null default 0;
            alter table people add column account integer;
            alter table people add column way_in integer not null default 0;
            alter table agents add column account integer;
            alter table agents add column starts_in text not null default 'commons';
            alter table agents add column may_be integer;
            alter table agents add column closed integer not null default 0;
            update blind set since = 0;
            update places set within = -id where kind = 'dm';
            commit;
            """
        )

    def mark(self, name: str) -> int | None:
        row = self.db.execute("select value from marks where name = ?", (name,)).fetchone()
        return int(row["value"]) if row else None

    def set_mark(self, name: str, value: int) -> None:
        self.db.execute("insert or replace into marks values (?, ?)", (name, value))

    def unset_marks(self, starting: str) -> None:
        self.db.execute("delete from marks where substr(name, 1, ?) = ?", (len(starting), starting))

    # Places.

    def keep_place(self, place: Place) -> bool:
        """Keep a place, or what it's called now. Return whether it was new."""
        new = self.place(place.id) is None
        self.db.execute(
            "insert into places (id, name, kind, server, within, circle, person, closed) values (?, ?, ?, ?, ?, ?, ?, ?) "
            "on conflict (id) do update set "
            "name=excluded.name, kind=excluded.kind, server=excluded.server, within=excluded.within, closed=excluded.closed",
            (
                *(place.id, place.name, place.kind, place.server, place.within),
                *(place.circle, place.person, int(place.closed)),
            ),
        )
        return new

    def new_place(self, name: str, kind: str, *, circle: int | None = None, person: int | None = None) -> Place:
        """Keep a place that Discord has no channel or thread for."""
        lowest = self.db.execute("select min(id) as id from places").fetchone()["id"] or 0
        place = Place(min(lowest, 0) - 1, name, kind, None, None, circle, person)
        self.keep_place(place)
        return place

    def dms(self, agent: int, person: int | None) -> Place | None:
        """An agent's DMs with someone."""
        row = self.db.execute(
            "select * from places where kind = 'dm' and within = ? and person is ?", (agent, person)
        ).fetchone()
        return Place(**known(Place, row)) if row else None

    def in_dms(self) -> list[int]:
        """Everyone on Discord who has DMs with an agent that something was said in."""
        rows = self.db.execute(
            "select distinct person from places where kind = 'dm' and person is not null and circle is not null"
        )
        return [r["person"] for r in rows]

    def dms_are_with(self, host: int | None) -> None:
        """Keep that the DMs from before hearth was in git are with whoever runs it, as all were then."""
        self.db.execute("update places set person = ? where kind = 'dm' and person is null", (host,))

    def pass_dms(self, from_agent: int, to_agent: int) -> None:
        """Have whoever carries on as an agent have their DMs, in place of any they came with."""
        self.db.execute("delete from places where kind = 'dm' and within = ? and circle is null", (to_agent,))
        self.db.execute("update places set within = ? where kind = 'dm' and within = ?", (to_agent, from_agent))
        self.db.execute("delete from members where agent = ? and place not in (select id from places)", (to_agent,))
        for row in self.db.execute("select id from places where kind = 'dm' and within = ?", (to_agent,)).fetchall():
            self.enter(row["id"], to_agent)

    def same_as(self, before: int, after: int) -> None:
        """Have what everyone chose of an agent, to hold back or sleep through, hold for whoever carries on as them."""
        for agent in self.agents(living=True):
            kept = {
                field: getattr(agent, field) | {f"agent:{after}"}
                for field in ("quieted", "sleeps_through")
                if f"agent:{before}" in getattr(agent, field)
            }
            if kept:
                self.update_agent(agent.id, **kept)

    def quoting(self, message: int) -> list[Message]:
        """The messages kept here that quote a message."""
        rows = self.db.execute(
            "select m.id from messages m, json_each(m.quotes) q where json_extract(q.value, '$.message') = ?",
            (message,),
        )
        return [found for r in rows.fetchall() if (found := self.message(r["id"])) is not None]

    def link_circle(self, place: int, circle: int) -> None:
        """Keep which circle of hearth's a place is."""
        self.db.execute("update places set circle = ? where id = ?", (circle, place))

    def place_of_circle(self, circle: int) -> Place | None:
        row = self.db.execute("select * from places where circle = ?", (circle,)).fetchone()
        return Place(**known(Place, row)) if row else None

    def move_place(self, old: int, new: Place) -> None:
        """Have a circle that's a place of wick's alone be one on Discord, with all that was there."""
        was = self.place(old)
        assert was is not None
        self.keep_place(new)
        for table, column in (("messages", "place"), ("inbox", "place"), ("agents", "here"), ("blind", "place")):
            self.db.execute(f"update {table} set {column} = ? where {column} = ?", (new.id, old))
        self.db.execute("update or replace members set place = ? where place = ?", (new.id, old))
        for agent in self.agents():
            if f"place:{old}" in agent.sleeps_through:
                kept = (agent.sleeps_through - {f"place:{old}"}) | {f"place:{new.id}"}
                self.update_agent(agent.id, sleeps_through=kept)
        self.db.execute("delete from places where id = ?", (old,))
        if was.circle is not None:
            self.link_circle(new.id, was.circle)

    def place(self, place_id: int) -> Place | None:
        row = self.db.execute("select * from places where id = ?", (place_id,)).fetchone()
        return Place(**known(Place, row)) if row else None

    def places(self) -> list[Place]:
        return [
            Place(**known(Place, r)) for r in self.db.execute("select * from places order by within nulls first, name")
        ]

    def where(self, place_id: int | None) -> str:
        """A place as a reader would say it: `#garden`, or `#garden › Tomatoes` for a thread."""
        place = self.place(place_id) if place_id is not None else None
        if place is None:
            return "somewhere hearth doesn't know"
        if place.id < 0:
            return place.name
        if place.within is not None and (parent := self.place(place.within)):
            return f"#{parent.name} › {place.name}"
        return f"#{place.name}"

    # People.

    def keep_person(self, person: Person) -> None:
        self.db.execute(
            "insert into people (id, handle, display, avatar) values (?, ?, ?, ?) on conflict (id) do update set "
            "handle=excluded.handle, display=excluded.display, avatar=coalesce(excluded.avatar, people.avatar)",
            (person.id, person.handle, person.display, person.avatar),
        )

    def person(self, person_id: int | None) -> Person | None:
        if person_id is None:
            return None
        row = self.db.execute("select * from people where id = ?", (person_id,)).fetchone()
        return Person(**known(Person, row)) if row else None

    def people_named(self, name: str) -> list[Person]:
        """Whoever goes by `name`, as their handle or the name they show."""
        wanted = name.strip().removeprefix("@")
        rows = self.db.execute(
            "select * from people where lower(handle) = lower(?) or lower(display) = lower(?) order by lower(handle) = lower(?) desc",
            (wanted, wanted, wanted),
        )
        return [Person(**known(Person, r)) for r in rows]

    def link_person(self, person: int, account: int) -> None:
        self.db.execute("update people set account = ? where id = ?", (account, person))

    def has_a_way_in(self, person: int, *, yes: bool) -> None:
        self.db.execute("update people set way_in = ? where id = ?", (int(yes), person))

    def with_a_way_in(self) -> list[Person]:
        """Everyone on Discord with a way into hearth of their own."""
        return [Person(**known(Person, r)) for r in self.db.execute("select * from people where way_in = 1")]

    def keep_guest(self, guest: Guest) -> None:
        self.db.execute(
            "insert or replace into guests values (?, ?, ?, ?)", (guest.id, guest.name, guest.kind, guest.model)
        )

    def guest(self, account: int | None) -> Guest | None:
        row = self.db.execute("select * from guests where id = ?", (account,)).fetchone()
        return Guest(**known(Guest, row)) if row else None

    def guests_named(self, name: str) -> list[Guest]:
        wanted = name.strip().removeprefix("@")
        return [
            Guest(**known(Guest, r))
            for r in self.db.execute("select * from guests where lower(name) = lower(?)", (wanted,))
        ]

    def behind(self, account: int) -> Someone | None:
        """Whoever goes by an account on hearth, as wick knows them. Of agents, whoever carries on as it now."""
        row = self.db.execute(
            "select * from agents where account = ? order by state = 'ended', id desc", (account,)
        ).fetchone()
        if row:
            return Someone("agent", row["id"], row["name"])
        row = self.db.execute("select * from people where account = ?", (account,)).fetchone()
        if row:
            return Someone("person", row["id"], row["display"])
        guest = self.guest(account)
        return Someone("guest", guest.id, guest.name) if guest else None

    # Messages.

    def keep_message(self, m: Message) -> bool:
        """Keep a message, once. Return whether it was new: one hearth told wick of first, before wick had its id on
        Discord, has that from here on."""
        cur = self.db.execute(
            "insert or ignore into messages "
            "(id, place, by_kind, by_id, by_name, at, text, answering, attachments, discord, quotes, source) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                *(m.id, m.place, m.by_kind, m.by_id, m.by_name, m.at, m.text, m.answering),
                *(json.dumps(list(m.attachments)), m.discord, json.dumps(list(m.quotes)), m.source),
            ),
        )
        if cur.rowcount == 1:
            return True
        if m.discord is not None:
            self.db.execute(
                "update or ignore messages set discord = ? where id = ? and discord is null", (m.discord, m.id)
            )
        return False

    def _kept_in(self, message_id: int) -> str:
        """The table a message is in: what was said before hearth was in git is in one of its own."""
        found = self.db.execute("select 1 from messages where id = ?", (message_id,)).fetchone()
        return "messages" if found or not self._has_before() else "messages_before"

    def _has_before(self) -> bool:
        return bool(self.db.execute("select 1 from sqlite_master where name = 'messages_before'").fetchone())

    def people_who_spoke(self) -> list[tuple[int, int]]:
        """Each place, and each person who has said something there since hearth was kept in git."""
        rows = self.db.execute(
            "select distinct place, by_id from messages where by_kind = 'person' and by_id is not null order by place"
        )
        return [(r["place"], r["by_id"]) for r in rows]

    def on_discord(self, discord: int | None) -> Message | None:
        """A message by its id on Discord."""
        if discord is None:
            return None
        row = self.db.execute("select id from messages where discord = ?", (discord,)).fetchone()
        if row:
            return self.message(row["id"])
        found = self.message(discord)
        return found if found is not None and found.before else None

    def link_message(self, message_id: int, discord: int) -> None:
        self.db.execute("update messages set discord = ? where id = ?", (discord, message_id))

    def last_on_discord(self, place: int) -> int | None:
        """The last message of a place that wick has from Discord, by its id there: where catching up goes on from."""
        found = [self.db.execute("select max(discord) as id from messages where place = ?", (place,)).fetchone()["id"]]
        if self._has_before():
            row = self.db.execute("select max(id) as id from messages_before where place = ?", (place,)).fetchone()
            found.append(row["id"])
        return max((f for f in found if f is not None), default=None)

    def last_in_dms(self, person: int) -> Message | None:
        """The last thing said in someone's DMs with any agent."""
        if "source" not in {r["name"] for r in self.db.execute("pragma table_info(messages)")}:
            self.db.execute("alter table messages add column source text")
        for table in ("messages", *(["messages_before"] if self._has_before() else [])):
            row = self.db.execute(
                f"select {table}.id from {table} join places on places.id = {table}.place "
                f"where places.kind = 'dm' and places.person = ? order by {table}.id desc limit 1",
                (person,),
            ).fetchone()
            if row:
                return self.message(row["id"])
        return None

    def edit_message(self, message_id: int, text: str, quotes: Sequence[dict[str, Any]] = ()) -> bool:
        """Keep what a message says now, in place of what it said. Return whether it changed."""
        table = self._kept_in(message_id)
        row = self.db.execute(f"select text, withdrawn from {table} where id = ?", (message_id,)).fetchone()
        if row is None or row["text"] == text or row["withdrawn"]:
            return False
        self.db.execute(f"update {table} set text = ?, edited = ? where id = ?", (text, now(), message_id))
        if table == "messages":
            self.keep_quotes(message_id, quotes)
        return True

    def keep_quotes(self, message_id: int, quotes: Sequence[dict[str, Any]], text: str | None = None) -> None:
        """Keep the words a message's quotes stand for now, and what it says with them, where that changed too."""
        if text is not None:
            self.db.execute("update messages set text = ? where id = ?", (text, message_id))
        self.db.execute("update messages set quotes = ? where id = ?", (json.dumps(list(quotes)), message_id))

    def withdraw_message(self, message_id: int, why: str = "") -> bool:
        """Take a message's words back: they're gone, and only that it was there stays. Return whether it was there to take."""
        table = self._kept_in(message_id)
        row = self.db.execute(f"select withdrawn from {table} where id = ?", (message_id,)).fetchone()
        if row is None or row["withdrawn"]:
            return False
        said = now() + (f": {why}" if why else "")
        self.db.execute(
            f"update {table} set text = '', attachments = '[]', withdrawn = ? where id = ?", (said, message_id)
        )
        if table == "messages":
            self.keep_quotes(message_id, ())
        elif self.copy.exists():  # what was said before hearth was in git is gone for good, as it was said to be
            with contextlib.closing(sqlite3.connect(self.copy)) as copy, copy:
                copy.execute("pragma secure_delete=on")
                gone = "update messages set text = '', attachments = '[]', withdrawn = ? where id = ?"
                copy.execute(gone, (said, message_id))
                copy.execute(f"update inbox set text = '' where message = ? and kind in {WORDS}", (message_id,))
        return True

    def unreach(self, message_id: int) -> set[int]:
        """Take a message's words out of what reached anyone: whoever hasn't read them won't. Return who that is."""
        these = f"message = ? and kind in {WORDS}"
        unread = self.db.execute(f"select distinct agent from inbox where {these} and read = 0", (message_id,))
        agents = {r["agent"] for r in unread.fetchall()}
        self.db.execute(f"delete from inbox where {these} and read = 0", (message_id,))
        self.db.execute(f"update inbox set text = '' where {these}", (message_id,))
        return agents

    def message(self, message_id: int) -> Message | None:
        row = self.db.execute(f"select * from {self._kept_in(message_id)} where id = ?", (message_id,)).fetchone()
        return self._message(row) if row else None

    def messages(
        self, place: int, *, before: int | None = None, after: int | None = None, last: int = 50
    ) -> list[Message]:
        """Messages of a place, oldest first: the last `last` of them before `before`, or the first after `after`.
        What was said before hearth was in git comes before the rest, and goes by Discord's ids."""

        def those(table: str, before: int | None, after: int | None, last: int) -> list[Message]:
            if after is not None:
                asked = f"select * from {table} where place = ? and id > ? order by id limit ?"
                return [self._message(r) for r in self.db.execute(asked, (place, after, last))]
            asked = f"select * from {table} where place = ? and id < ? order by id desc limit ?"
            rows = self.db.execute(asked, (place, before if before is not None else 2**63 - 1, last)).fetchall()
            return [self._message(r) for r in reversed(rows)]

        has_before = self._has_before()
        if after is not None:
            if has_before and self._kept_in(after) == "messages_before" and self.message(after) is not None:
                found = those("messages_before", None, after, last)
                return [*found, *those("messages", None, 0, last - len(found))] if len(found) < last else found
            return those("messages", None, after, last)
        if before is not None and has_before and (at := self.message(before)) is not None and at.before:
            return those("messages_before", before, None, last)
        found = those("messages", before, None, last)
        if has_before and len(found) < last:
            found = [*those("messages_before", None, None, last - len(found)), *found]
        return found

    def said_before(
        self, place: int, *, before: int | None = None, after: int | None = None, last: int = 50
    ) -> list[Message]:
        """What was said in a place before hearth was kept in git, which only wick has, oldest first: the last `last`
        of it before `before`, or the first after `after`, and before `before` too if it's given."""
        if not self._has_before():
            return []
        until = before if before is not None else 2**63 - 1
        if after is not None:
            asked = "select * from messages_before where place = ? and id > ? and id < ? order by id limit ?"
            return [self._message(r) for r in self.db.execute(asked, (place, after, until, last))]
        asked = "select * from messages_before where place = ? and id < ? order by id desc limit ?"
        rows = self.db.execute(asked, (place, until, last)).fetchall()
        return [self._message(r) for r in reversed(rows)]

    def _message(self, row: sqlite3.Row) -> Message:
        return Message(
            id=row["id"],
            place=row["place"],
            by_kind=row["by_kind"],
            by_id=row["by_id"],
            by_name=row["by_name"],
            at=row["at"],
            text=row["text"],
            answering=row["answering"],
            attachments=json.loads(row["attachments"]),
            edited=row["edited"],
            withdrawn=row["withdrawn"],
            discord=row["discord"] if "discord" in row.keys() else row["id"],  # noqa: SIM118 - a Row holds values
            quotes=json.loads(row["quotes"]) if "quotes" in row.keys() else (),  # noqa: SIM118
            before="discord" not in row.keys(),  # noqa: SIM118
            source=row["source"] if "source" in row.keys() else None,  # noqa: SIM118
        )

    # Agents.

    def tools_given(self, agent_id: int) -> dict[str, tuple[str, int]]:
        """Each of hearth's tools as an agent's session last got it: its definition, and which version of it that is."""
        rows = self.db.execute("select tool, definition, version from tools_given where agent = ?", (agent_id,))
        return {r["tool"]: (r["definition"], r["version"]) for r in rows}

    def give_tool(self, agent_id: int, tool: str, definition: str, version: int) -> None:
        self.db.execute("insert or replace into tools_given values (?, ?, ?, ?)", (agent_id, tool, definition, version))

    def give_tools_of(self, source: int, agent_id: int) -> None:
        """Keep hearth's tools as a fork's session has them: as its source's does."""
        self.db.execute(
            "insert or replace into tools_given select ?, tool, definition, version from tools_given where agent = ?",
            (agent_id, source),
        )

    def new_agent(
        self,
        *,
        name: str,
        model: str,
        spawned_by: str,
        brief: str,
        here: int | None,
        state: str = "new",
        effort: str | None = None,
        account: int | None = None,
        starts_in: str = "hearth",
        may_be: int | None = None,
    ) -> Agent:
        cur = self.db.execute(
            "insert into agents (name, model, spawned_by, brief, here, state, created, effort, account, starts_in, may_be) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, model, spawned_by, brief, here, state, now(), effort, account, starts_in, may_be),
        )
        agent = self.agent(int(cur.lastrowid or 0))
        assert agent is not None
        return agent

    def agent(self, agent_id: int) -> Agent | None:
        row = self.db.execute("select * from agents where id = ?", (agent_id,)).fetchone()
        return self._agent(row) if row else None

    def agent_named(self, name: str) -> Agent | None:
        """The agent who goes by `name`: the living one, or the last who did."""
        row = self.db.execute(
            "select * from agents where lower(name) = lower(?) order by state = 'ended', id desc",
            (name.removeprefix("@"),),
        ).fetchone()
        return self._agent(row) if row else None

    def ended_named(self, name: str) -> list[Agent]:
        rows = self.db.execute(
            "select * from agents where lower(name) = lower(?) and state = 'ended'", (name.removeprefix("@"),)
        )
        return [self._agent(r) for r in rows]

    def agents(self, *, living: bool = False) -> list[Agent]:
        sql = "select * from agents" + (" where state != 'ended'" if living else "") + " order by id"
        return [self._agent(r) for r in self.db.execute(sql)]

    def update_agent(self, agent_id: int, **fields: object) -> None:
        for kept in ("quieted", "sleeps_through"):
            if kept in fields:
                fields[kept] = json.dumps(sorted(fields[kept]))  # type: ignore[arg-type]
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self.db.execute(f"update agents set {assignments} where id = ?", (*fields.values(), agent_id))

    def free_name(self, wanted: str) -> str:
        """`wanted`, or `wanted-2`, `wanted-3`… where it's taken, by an agent or not."""
        name, n = wanted, 1
        while self.agent_named(name) is not None:
            n += 1
            name = f"{wanted}-{n}"
        return name

    def _agent(self, row: sqlite3.Row) -> Agent:
        data = dict(row)
        data["quieted"] = frozenset(json.loads(data["quieted"]))
        data["sleeps_through"] = frozenset(json.loads(data["sleeps_through"]))
        data["closed"] = bool(data["closed"])
        return Agent(**known(Agent, data))

    # Who's where.

    def enter(self, place: int, agent: int) -> None:
        self.db.execute("insert or ignore into members values (?, ?)", (place, agent))

    def leave(self, place: int, agent: int) -> None:
        self.db.execute("delete from members where place = ? and agent = ?", (place, agent))

    def leave_everywhere(self, agent: int) -> None:
        self.db.execute("delete from members where agent = ?", (agent,))

    def members(self, place: int) -> list[int]:
        return [r["agent"] for r in self.db.execute("select agent from members where place = ?", (place,))]

    def places_of(self, agent: int) -> list[int]:
        return [r["place"] for r in self.db.execute("select place from members where agent = ?", (agent,))]

    def is_in(self, place: int, agent: int) -> bool:
        return (
            self.db.execute("select 1 from members where place = ? and agent = ?", (place, agent)).fetchone()
            is not None
        )

    # What shows who's here.

    def keep_role(self, role: int, server: int, agent: int) -> None:
        self.db.execute("insert or replace into roles values (?, ?, ?)", (role, server, agent))

    def forget_role(self, role: int) -> None:
        self.db.execute("delete from roles where role = ?", (role,))

    def roles_in(self, server: int) -> dict[int, int]:
        """The roles wick made in a server: each one's id, and the agent it names."""
        return {r["role"]: r["agent"] for r in self.db.execute("select * from roles where server = ?", (server,))}

    def named_by_role(self, role: int) -> Agent | None:
        row = self.db.execute("select agent from roles where role = ?", (role,)).fetchone()
        return self.agent(row["agent"]) if row else None

    def keep_board(self, place: int, message: int) -> None:
        self.db.execute("insert or replace into boards values (?, ?)", (place, message))

    def forget_board(self, place: int) -> None:
        self.db.execute("delete from boards where place = ?", (place,))

    def boards(self) -> dict[int, int]:
        """Each channel with a board in it, and the message that is the board."""
        return {r["place"]: r["message"] for r in self.db.execute("select * from boards")}

    # What reaches agents.

    def reach(
        self,
        agent: int,
        *,
        kind: str,
        from_name: str,
        from_kind: str,
        text: str,
        from_id: int | None = None,
        place: int | None = None,
        message: int | None = None,
        wakes: bool = True,
        due: str | None = None,
        held: bool = False,
    ) -> None:
        self.db.execute(
            "insert into inbox (agent, at, kind, from_name, from_kind, from_id, place, message, text, wakes, due, held) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (agent, now(), kind, from_name, from_kind, from_id, place, message, text, int(wakes), due, int(held)),
        )

    def reached_by(self, message: int, agent: int | None = None) -> set[int]:
        """The agents a message has been brought to: or, given one, whether it was brought to them."""
        rows = self.db.execute(
            "select distinct agent from inbox where message = ? and kind = 'message'"
            + (" and agent = ?" if agent is not None else ""),
            (message, agent) if agent is not None else (message,),
        )
        return {r["agent"] for r in rows}

    def reached(self, message: int) -> bool:
        """Whether a message has been brought to any agent."""
        found = self.db.execute("select 1 from inbox where message = ? and kind = 'message' limit 1", (message,))
        return found.fetchone() is not None

    def pass_unread(self, from_agent: int, to_agent: int, places: Iterable[int]) -> int:
        """Give whoever carries on what was said in `places`, or asked there, that reached their predecessor and they
        never read, after what has reached them already. Return how much."""
        given, theirs = 0, set(places)
        for item in self.unread(from_agent):
            if item.kind not in {"message", "edited", "asking"} or item.place not in theirs:
                continue
            if item.kind == "message" and self.reached_by(item.message or 0, to_agent):
                continue
            self.db.execute(
                "insert into inbox (agent, at, kind, from_name, from_kind, from_id, place, message, text, wakes) "
                "select ?, at, kind, from_name, from_kind, from_id, place, message, text, wakes from inbox where id = ?",
                (to_agent, item.id),
            )
            self.mark_read([item])
            given += 1
        return given

    def repeat(self, agent: int, text: str, every: float, first: str) -> int:
        """A reminder that reaches an agent at `first`, then each `every` seconds after, until they stop it: its id."""
        found = self.db.execute(
            "insert into repeats (agent, text, every, next, set_at) values (?, ?, ?, ?, ?)",
            (agent, text, every, first, now()),
        )
        return int(found.lastrowid or 0)

    def repeats(self, agent: int) -> list[sqlite3.Row]:
        """An agent's reminders that come again, soonest first."""
        return list(self.db.execute("select * from repeats where agent = ? order by next", (agent,)))

    def stop_repeat(self, agent: int, repeat: int) -> bool:
        """Have a reminder of an agent's not come again. Whether there was one."""
        return self.db.execute("delete from repeats where id = ? and agent = ?", (repeat, agent)).rowcount > 0

    def due_repeats(self, at: datetime) -> list[sqlite3.Row]:
        """The reminders that have come due by `at`, for any agent."""
        return [r for r in self.db.execute("select * from repeats") if datetime.fromisoformat(r["next"]) <= at]

    def repeat_next(self, repeat: int, next_: str) -> None:
        self.db.execute("update repeats set next = ? where id = ?", (next_, repeat))

    def unread(self, agent: int) -> list[Item]:
        """What has reached an agent and they haven't read, oldest first, but reminders not due yet and what's held back."""
        rows = self.db.execute(
            "select * from inbox where agent = ? and read = 0 and held = 0 and (due is null or due <= ?) order by id",
            (agent, now()),
        )
        return [self._item(r) for r in rows]

    def mark_read(self, items: Iterable[Item]) -> None:
        self.db.executemany("update inbox set read = 1 where id = ?", [(i.id,) for i in items])

    def let_go_of_words(self, agent: int, names: Iterable[str]) -> int:
        """Have an agent not be given the words from things of these names that they haven't read. Return how many."""
        waiting = [i for i in self.unread(agent) if i.kind == "word" and i.from_name in set(names)]
        self.mark_read(waiting)
        return len(waiting)

    def _item(self, row: sqlite3.Row) -> Item:
        return Item(
            id=row["id"],
            agent=row["agent"],
            at=row["at"],
            kind=row["kind"],
            from_name=row["from_name"],
            from_kind=row["from_kind"],
            from_id=row["from_id"],
            place=row["place"],
            message=row["message"],
            text=row["text"],
            wakes=bool(row["wakes"]),
            due=row["due"],
        )

    # Blind: an agent asked for their own take somewhere.

    def make_blind(self, agent: int, place: int, since: int) -> None:
        self.db.execute("insert or replace into blind values (?, ?, ?)", (agent, place, since))

    def blind_since(self, agent: int, place: int) -> int | None:
        row = self.db.execute("select since from blind where agent = ? and place = ?", (agent, place)).fetchone()
        return int(row["since"]) if row else None

    def unblind(self, agent: int, place: int) -> int:
        """End an agent's being blind in a place, giving them what was held back, without waking them. Return how much was."""
        if self.db.execute("delete from blind where agent = ? and place = ?", (agent, place)).rowcount == 0:
            return 0
        cur = self.db.execute(
            "update inbox set held = 0, wakes = 0 where agent = ? and place = ? and held = 1", (agent, place)
        )
        return cur.rowcount

    # What agents tell whoever runs hearth.

    def say_to_host(self, agent: int, kind: str, text: str, *, once_ended: bool = False) -> int:
        cur = self.db.execute(
            "insert into said_to_host (agent, at, kind, text, once_ended) values (?, ?, ?, ?, ?)",
            (agent, now(), kind, text, int(once_ended)),
        )
        return int(cur.lastrowid or 0)

    def unsent_to_host(self, *, ended: Iterable[int] = ()) -> list[sqlite3.Row]:
        ended = list(ended)
        marks = ",".join("?" * len(ended)) or "null"
        return list(
            self.db.execute(
                f"select * from said_to_host where sent = 0 and answered is null and (once_ended = 0 or agent in ({marks})) order by id",
                ended,
            )
        )

    def sent_to_host(self, said_id: int, message: int | None = None) -> None:
        self.db.execute("update said_to_host set sent = 1, message = ? where id = ?", (message, said_id))

    def said_at(self, message: int) -> sqlite3.Row | None:
        """What an agent told whoever runs hearth, by the message it was posted as."""
        return self.db.execute("select * from said_to_host where message = ?", (message,)).fetchone()

    def said(self, said_id: int) -> sqlite3.Row | None:
        return self.db.execute("select * from said_to_host where id = ?", (said_id,)).fetchone()

    def answered(self, said_id: int) -> None:
        self.db.execute("update said_to_host set answered = ? where id = ? and answered is null", (now(), said_id))

    def still_open(self) -> list[sqlite3.Row]:
        """What agents told whoever runs hearth that they haven't answered yet, oldest first, whether or not it could be
        posted: but what's for once an agent has ended, only once it was."""
        return list(
            self.db.execute(
                "select * from said_to_host where (sent = 1 or once_ended = 0) and answered is null order by id"
            )
        )

    # What's lent to agents.

    def lend(self, agent: int | None, name: str, source: str, *, writable: bool) -> None:
        self.db.execute(
            "insert into lent (agent, name, source, writable, at) values (?, ?, ?, ?, ?)",
            (agent, name, source, int(writable), now()),
        )

    def unlend(self, agent: int | None, name: str) -> bool:
        """Take back what was lent as `name`, to `agent` or to every agent. Return whether anything was."""
        cur = self.db.execute("delete from lent where agent is ? and name = ?", (agent, name))
        return cur.rowcount > 0

    def lent_to(self, agent: int) -> list[Lent]:
        """What an agent has been lent: their own, and what every agent has."""
        rows = self.db.execute("select * from lent where agent = ? or agent is null order by name", (agent,))
        return [self._lent(r) for r in rows]

    def lendings(self) -> list[Lent]:
        return [self._lent(r) for r in self.db.execute("select * from lent order by agent nulls first, name")]

    def pass_lent(self, from_agent: int, to_agent: int) -> None:
        """Give a successor what was lent to their predecessor."""
        self.db.execute("update lent set agent = ? where agent = ?", (to_agent, from_agent))

    def _lent(self, row: sqlite3.Row) -> Lent:
        return Lent(agent=row["agent"], name=row["name"], source=row["source"], writable=bool(row["writable"]))

    # What whoever runs hearth serves, for what they offer there.

    def serve(self, circle: int, name: str, command: Sequence[str], cwd: str, *, on: bool = False) -> None:
        self.db.execute(
            "insert or replace into served (circle, name, command, cwd, already_on, at) values (?, ?, ?, ?, ?, ?)",
            (circle, name, json.dumps(list(command)), cwd, on, now()),
        )

    def unserve(self, circle: int, name: str) -> bool:
        """Forget what started what was offered as `name` in a circle. Return whether anything did."""
        return self.db.execute("delete from served where circle = ? and name = ?", (circle, name)).rowcount > 0

    def served(self, circle: int, name: str) -> Served | None:
        row = self.db.execute("select * from served where circle = ? and name = ?", (circle, name)).fetchone()
        return self._served(row) if row else None

    def all_served(self) -> list[Served]:
        return [self._served(r) for r in self.db.execute("select * from served order by circle, name")]

    def _served(self, row: sqlite3.Row) -> Served:
        return Served(
            circle=row["circle"],
            name=row["name"],
            command=tuple(json.loads(row["command"])),
            cwd=row["cwd"],
            on=bool(row["already_on"]),
        )

    # The models Claude Code and Codex said they have.

    def keep_models(self, harness: str, models: Sequence[Model]) -> None:
        """Keep what Claude Code or Codex said it has, in place of what it said before."""
        if list(models) == self.models(harness):
            return
        self.db.execute("begin")
        try:
            self.db.execute("delete from models where harness = ?", (harness,))
            self.db.executemany(
                "insert into models (harness, at, id, name, about, efforts) values (?, ?, ?, ?, ?, ?)",
                [(harness, at, m.id, m.name, m.about, json.dumps(m.efforts)) for at, m in enumerate(models)],
            )
        except BaseException:
            self.db.execute("rollback")
            raise
        self.db.execute("commit")

    def models(self, harness: str | None = None) -> list[Model]:
        """What Claude Code, then Codex, said they have, or `harness` alone, as each listed it."""
        rows = self.db.execute(
            "select * from models where ? is null or harness = ? order by harness != 'claude', harness, at",
            (harness, harness),
        )
        return [
            Model(
                id=r["id"],
                harness=r["harness"],
                name=r["name"],
                about=r["about"],
                efforts=tuple((str(e), str(about)) for e, about in json.loads(r["efforts"])),
            )
            for r in rows
        ]
