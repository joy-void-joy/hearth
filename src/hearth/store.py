"""Everything hearth keeps, in one SQLite file.

- `places`: every channel and thread of the servers hearth is for, and each
  agent's DMs with whoever runs hearth (`dm`, by the agent's id, negated).
- `people`: everyone who has written there, by their Discord id: their handle,
  and the name they show.
- `messages`: everything said there, as it was written, whatever Discord shows
  of it. An edit replaces what it said; a message taken back keeps only that
  it was there.
- `agents`: each agent, their session, where their last words go, how they
  want what reaches them (held back, or heard without being woken), and how
  hard their model thinks.
- `members`: who's in each place, of the agents.
- `tools_given`: how each of hearth's tools was as an agent's session last got it.
- `roles` and `boards`: what hearth made on Discord to show who's here.
- `inbox`: what has reached each agent, read or not, and what's held back from
  them while they're blind somewhere (`blind`), until they've spoken there.
- `said_to_host`: what agents told whoever runs hearth, of how it was for
  them, or of what got in their way.
- `lent`: the folders whoever runs hearth lends agents, each to one agent, or
  to every agent, those to come included.
- `offered`: the MCP servers whoever runs hearth offers agents, likewise,
  each run on the machine for whoever takes it.

Agents read from here, never from Discord's API, so what they read is what was
said.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
create table if not exists places (
    id integer primary key,
    name text not null,
    kind text not null,          -- channel, forum, thread, private thread
    server integer,
    within integer               -- the channel a thread is in
);
create table if not exists people (
    id integer primary key,      -- their Discord id
    handle text not null,        -- their Discord username: unique, and stable
    display text not null,       -- the name they show here
    avatar text
);
create table if not exists messages (
    id integer primary key,
    place integer not null,
    by_kind text not null,       -- person, agent, hearth
    by_id integer,               -- a person's Discord id, or an agent's id
    by_name text not null,       -- the name they showed as they wrote it
    at text not null,
    text text not null,
    answering integer,
    attachments text not null default '[]',
    edited text,                 -- when it last changed
    withdrawn text               -- when it was taken back, and why if they said: its words are gone
);
create index if not exists messages_by_place on messages (place, id);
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
    warned integer not null default 0     -- how many context warnings they've had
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
create table if not exists offered (
    agent integer,               -- the agent it's offered to, or null for every agent
    name text not null,          -- its name in their `~/mcp.json`
    command text not null,       -- what starts it, on the machine: a JSON list
    cwd text not null,           -- where it starts
    already_on integer not null, -- whether it starts without being named there, unless they turn it off
    at text not null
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
"""


def now() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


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

    @property
    def is_thread(self) -> bool:
        return self.kind in {"thread", "private thread"}

    @property
    def is_dm(self) -> bool:
        return self.kind == "dm"

    @property
    def private(self) -> bool:
        return self.kind in {"private thread", "dm"}


@dataclass(frozen=True)
class Person:
    id: int
    handle: str
    display: str
    avatar: str | None


@dataclass(frozen=True)
class Someone:
    """A person or an agent, as a tool or a command names them."""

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


@dataclass(frozen=True)
class Lent:
    """A folder lent to an agent, or to every agent (`agent` none), at `/lent/<name>` in their room."""

    agent: int | None
    name: str
    source: str
    writable: bool


@dataclass(frozen=True)
class Offer:
    """An MCP server of whoever runs hearth's, offered to an agent, or to every agent (`agent` none): it runs on the machine."""

    agent: int | None
    name: str
    command: tuple[str, ...]
    cwd: str
    on: bool = False
    """Whether it starts with their session without being taken, unless they turn it off."""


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

    @property
    def from_key(self) -> str:
        return key(self.from_kind, self.from_id)


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.executescript(SCHEMA)

    # Places.

    def keep_place(self, place: Place) -> bool:
        """Keep a place, or what it's called now. Return whether it was new."""
        new = self.place(place.id) is None
        self.db.execute(
            "insert into places values (?, ?, ?, ?, ?) on conflict (id) do update set "
            "name=excluded.name, kind=excluded.kind, server=excluded.server, within=excluded.within",
            (place.id, place.name, place.kind, place.server, place.within),
        )
        return new

    def place(self, place_id: int) -> Place | None:
        row = self.db.execute("select * from places where id = ?", (place_id,)).fetchone()
        return Place(**row) if row else None

    def places(self) -> list[Place]:
        return [Place(**r) for r in self.db.execute("select * from places order by within nulls first, name")]

    def where(self, place_id: int | None) -> str:
        """A place as a reader would say it: `#garden`, or `#garden › Tomatoes` for a thread."""
        place = self.place(place_id) if place_id is not None else None
        if place is None:
            return "somewhere hearth doesn't know"
        if place.is_dm:
            return place.name
        if place.within is not None and (parent := self.place(place.within)):
            return f"#{parent.name} › {place.name}"
        return f"#{place.name}"

    # People.

    def keep_person(self, person: Person) -> None:
        self.db.execute(
            "insert into people values (?, ?, ?, ?) on conflict (id) do update set "
            "handle=excluded.handle, display=excluded.display, avatar=coalesce(excluded.avatar, people.avatar)",
            (person.id, person.handle, person.display, person.avatar),
        )

    def person(self, person_id: int | None) -> Person | None:
        if person_id is None:
            return None
        row = self.db.execute("select * from people where id = ?", (person_id,)).fetchone()
        return Person(**row) if row else None

    def people_named(self, name: str) -> list[Person]:
        """Whoever goes by `name`, as their handle or the name they show."""
        wanted = name.strip().removeprefix("@")
        rows = self.db.execute(
            "select * from people where lower(handle) = lower(?) or lower(display) = lower(?) order by lower(handle) = lower(?) desc",
            (wanted, wanted, wanted),
        )
        return [Person(**r) for r in rows]

    # Messages.

    def keep_message(self, m: Message) -> bool:
        """Keep a message, once. Return whether it was new."""
        cur = self.db.execute(
            "insert or ignore into messages (id, place, by_kind, by_id, by_name, at, text, answering, attachments) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (m.id, m.place, m.by_kind, m.by_id, m.by_name, m.at, m.text, m.answering, json.dumps(list(m.attachments))),
        )
        return cur.rowcount == 1

    def edit_message(self, message_id: int, text: str) -> bool:
        """Keep what a message says now, in place of what it said. Return whether it changed."""
        row = self.db.execute("select text, withdrawn from messages where id = ?", (message_id,)).fetchone()
        if row is None or row["text"] == text or row["withdrawn"]:
            return False
        self.db.execute("update messages set text = ?, edited = ? where id = ?", (text, now(), message_id))
        return True

    def withdraw_message(self, message_id: int, why: str = "") -> bool:
        """Take a message's words back: they're gone, and only that it was there stays. Return whether it was there to take."""
        row = self.db.execute("select withdrawn from messages where id = ?", (message_id,)).fetchone()
        if row is None or row["withdrawn"]:
            return False
        said = now() + (f": {why}" if why else "")
        self.db.execute(
            "update messages set text = '', attachments = '[]', withdrawn = ? where id = ?", (said, message_id)
        )
        return True

    def message(self, message_id: int) -> Message | None:
        row = self.db.execute("select * from messages where id = ?", (message_id,)).fetchone()
        return self._message(row) if row else None

    def messages(
        self, place: int, *, before: int | None = None, after: int | None = None, last: int = 50
    ) -> list[Message]:
        """Messages of a place, oldest first: the last `last` of them before `before`, or the first after `after`."""
        if after is not None:
            rows = self.db.execute(
                "select * from messages where place = ? and id > ? order by id limit ?", (place, after, last)
            ).fetchall()
        else:
            rows = self.db.execute(
                "select * from messages where place = ? and id < ? order by id desc limit ?",
                (place, before if before is not None else 2**63 - 1, last),
            ).fetchall()
            rows.reverse()
        return [self._message(r) for r in rows]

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
    ) -> Agent:
        cur = self.db.execute(
            "insert into agents (name, model, spawned_by, brief, here, state, created, effort) values (?, ?, ?, ?, ?, ?, ?, ?)",
            (name, model, spawned_by, brief, here, state, now(), effort),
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
        return Agent(**data)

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
        """The roles hearth made in a server: each one's id, and the agent it names."""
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

    def unread(self, agent: int) -> list[Item]:
        """What has reached an agent and they haven't read, oldest first, but reminders not due yet and what's held back."""
        rows = self.db.execute(
            "select * from inbox where agent = ? and read = 0 and held = 0 and (due is null or due <= ?) order by id",
            (agent, now()),
        )
        return [self._item(r) for r in rows]

    def mark_read(self, items: Iterable[Item]) -> None:
        self.db.executemany("update inbox set read = 1 where id = ?", [(i.id,) for i in items])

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

    # What's offered to agents.

    def offer(self, agent: int | None, name: str, command: Sequence[str], cwd: str, *, on: bool = False) -> None:
        self.db.execute(
            "insert into offered (agent, name, command, cwd, already_on, at) values (?, ?, ?, ?, ?, ?)",
            (agent, name, json.dumps(list(command)), cwd, on, now()),
        )

    def unoffer(self, agent: int | None, name: str) -> bool:
        """Take back what was offered as `name`, to `agent` or to every agent. Return whether anything was."""
        return self.db.execute("delete from offered where agent is ? and name = ?", (agent, name)).rowcount > 0

    def offered_to(self, agent: int) -> list[Offer]:
        """What's offered to an agent: their own, and what every agent has. Their own first, where both have a name."""
        rows = self.db.execute(
            "select * from offered where agent = ? or agent is null order by agent is null, name", (agent,)
        )
        return [self._offer(r) for r in rows]

    def offers(self) -> list[Offer]:
        return [self._offer(r) for r in self.db.execute("select * from offered order by agent nulls first, name")]

    def pass_offered(self, from_agent: int, to_agent: int) -> None:
        """Give a successor what was offered to their predecessor."""
        self.db.execute("update offered set agent = ? where agent = ?", (to_agent, from_agent))

    def end_offers(self, agent: int) -> None:
        """Take back what was offered to an agent alone, as they end."""
        self.db.execute("delete from offered where agent = ?", (agent,))

    def _offer(self, row: sqlite3.Row) -> Offer:
        return Offer(
            agent=row["agent"],
            name=row["name"],
            command=tuple(json.loads(row["command"])),
            cwd=row["cwd"],
            on=bool(row["already_on"]),
        )
