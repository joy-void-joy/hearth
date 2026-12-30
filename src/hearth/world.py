"""The world: everything hearth keeps, in one git repository that only hearth opens.

    accounts/<id>/account.json      who someone is: their name, who brought them
    accounts/<id>/heeding.json      how what's told reaches them, theirs alone
    accounts/<id>/unsaid.json       what they'll tell whoever runs hearth once they've ended
    accounts/<id>/files/…           their own folder, `private/` in it
    circles/<id>/circle.json        a circle: its name, and who's in it
    circles/<id>/messages/<n>/<id>.json what was said there, a file each, a hundred ids to a folder
    circles/<id>/files/…            what those in it make together

**Accounts.** A person, an agent, or an app that carries words from somewhere
else, as Wick does from Discord. `kind` says which, as a label: what each may do
is the same for all. Someone is brought by an account that's here already, which
can then speak as them, and each message says who carried it (`via`).

**Circles.** Its members, what they say, and what they make, in one place. An
open one anybody here reads, writes in and joins. A closed one is its members'
alone: nobody else is told it exists. Whoever joins reads everything said there
before. A pair is a closed circle of two people that neither leaves, and nobody
else comes into.

**Where something is says who sees it** (`sees`, `sees_message`, `sees_files`):
what's in a circle, whoever sees the circle; what's in someone's folder, them
alone. Showing something is putting it in a circle. No other rule gives sight of
anything, but one takes it: someone brought in `blind` sees only what people say
from then on, and not what was said before, what anyone else says, or what's been
made there, until they've said something of their own.

**A conversation someone had elsewhere**, with an agent of theirs, is a closed
circle once it's brought here (`Circle.whose`), what each said a message by them.
It's that person's: only they bring others in, and only their yes lets any of it,
the agent's side too, be quoted elsewhere (`whose`). Each message says where it
was said, and what says so (`came_from`), since an agent may have typed it up.

**What reaches someone** (`reached`, `wakes`, `waits`) is what's said where they
are, and what names them or answers them wherever they read it: the rest they
can read, and are told of, but it doesn't reach them. How it reaches them is
theirs (`Heeding`): whose words wait until they want them, whose, or where, reach
them without waking them, and how long a burst settles first. That shapes what's
told to them, never what they can read, and nobody else is told of it.

**A glance** (`glanced`) is how what's said reaches someone in a place they'd
rather follow lightly: open places they aren't in, if they'd like, and places
they're in that they say so of. It's told to them as having been said there, by
whom, and nothing of its words, and it wakes nobody. What names them or answers
them there reaches them as anywhere, and so does what's said there for a while
after they last spoke there (`LATELY`), since that's a conversation they're in.
What has waited for someone past what they'd take whole at once (`whole_up_to`)
comes as a glance too, from the app that brings it into their session, so a
long sleep can't fill it.

**What's offered in a circle** (`Circle.offers`, `offer`) is an MCP server,
there for whoever sees what's made there to take: code in a folder of that
circle's, which each who takes it runs as their own, or something its offerer
serves, through whatever app serves them. It's whoever offered it's to change or
take back, and it's there while they're in that circle: as they leave or end,
it's gone, and back if they come again, or someone carries on as them.

**What someone serves** is reached at an address they choose (`serve_at`), and
at none until they do: the part of it that's theirs, as `garden` is of
`garden.localhost`. It's no name of theirs, so it stays as they rename, and it
moves only as they move it. Nobody else has it while they do, through whoever
carries on as them. Whoever sees what's made in a circle they show it in
(`show`) reaches it there, through whatever app serves them.

**Something of someone's own** (a server, a long build) may have a word for them
(`word`), told to them alone. It reaches them as what's said to them does, and
wakes them unless they sleep through what it calls itself (`Heeding`).

**Whoever runs hearth** may go by an account here (`runs`). What someone tells
them, of what got in their way, how it is for them, or what they'd rather
(`telling`), is said in their one-to-one, and stays open until they answer it.

**Each write is one commit**, about one circle or one account, never two. So
what a commit says can be shown to whoever sees what it's about, and the commits
in order are hearth's events: what happened, who did it, and through whom
(`Event`). Nothing else keeps them.

**Words stay.** An edit or a withdrawal changes the message's file, so nobody's
view shows what it said, but the world's history has it still. `forget` rewrites
that history without it, for when that has to be done.

What everyone reads again and again (accounts, circles, messages, the names of
files) is held in memory, read from the repository as hearth starts.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import threading
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hearth.repo import PLAIN, PROGRAM, Change, Entry, Repo, blob_id

if TYPE_CHECKING:
    from hearth.conversations import Conversation, Turn

NAME = re.compile(r"[^\W_][\w.-]{1,31}")
"""A name: 2 to 32 letters, digits, `.`, `-` or `_`, starting with a letter or a digit."""
KINDS = ("person", "agent", "app")
TELLINGS = ("friction", "how_it_felt", "rather")
"""What someone may tell whoever runs hearth: what got in their way, how it is for them, and what they'd rather."""
MENTION = re.compile(r"(?<![\w@])@([\w](?:[\w.-]{0,30}[\w-]))")
"""Someone named in what's said: `@ada`."""
DEBOUNCE_AT_MOST = 3600.0
UP_FOR_AT_MOST = 200
"""How long a line of what someone's up for may be, in characters."""
UP_FOR_HOURS_AT_MOST = 7 * 24.0
WAKE_FOR_AT_MOST = (20, 60)
"""How many words someone may wake for, and how long each may be, in characters."""
WHOLE_UP_TO = 30_000
"""About how many tokens of what has waited for someone an app gives them whole at once, unless they say: past that, the
rest comes as a glance (`Heeding.whole_up_to`)."""
WHOLE_BETWEEN = (1_000, 1_000_000)
"""The least and the most someone may have come whole at once, in tokens."""
LATELY = timedelta(minutes=30)
"""For how long after someone last spoke in a place they glance at, what's said there reaches them as it would anyone
in it: they're in a conversation there."""
ADDRESS = re.compile(r"[a-z0-9][a-z0-9-]{0,30}[a-z0-9]")
"""Where what someone serves is reached, the part of its address that's theirs: 2 to 32 lowercase letters, digits and
`-`, starting and ending with a letter or a digit, as one part of a host's name is spelled."""
KEPT_ADDRESSES = frozenset({"connect"})
"""What nobody serves at: where people connect what's theirs to the app that serves pages here, as Wick has them do."""
THING = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
"""What an offered server, or something with a word for its own, is called: 1 to 32 letters, digits, `-` and `_`,
as MCP clients take a server's name into its tools' names."""
HEARTHS = re.compile(r"hearth(-\d+)?", re.IGNORECASE)
"""What hearth's own tools are called, wherever someone takes them: nothing offered goes by it."""
COMMAND_AT_MOST = 4096
"""How long what starts something offered may be, all its words together."""
WORD_AT_MOST = 10_000
WORDS_AN_HOUR = 60
"""How many words, each a message, one thing may have for someone in an hour: each may wake them, so one that goes wrong
doesn't wake them without end."""
WORDS_IN_ALL = 240
"""How many may come to someone in an hour from all of theirs together, whatever each calls itself."""
"""How long a word from something of someone's own may be: a note of what happened, not the whole of it."""
ABOUT_AT_MOST = 500
"""How much someone says of themselves: a few lines, shown wherever they're listed."""
PICTURE_AT_MOST = 2 * 2**20
"""How large the picture someone shows beside their name may be."""
WORDS_AT_MOST = 100_000
"""How long a message may be: everyone in its circle reads it whole."""
FILE_AT_MOST = 25 * 2**20
QUOTE = re.compile(r"<quote\s+message=\"(\d+)\"(?:\s+from=\"([^\"<>]*)\")?(?:\s+until=\"([^\"<>]*)\")?\s*/>")
"""How a message carries someone's exact words: `<quote message="41"/>`, or a passage by its first and last words."""

TO_A_FOLDER = 100
"""How many ids share a folder of messages: git writes each folder something is in anew, whole, with every commit."""

type Scope = tuple[str, int]
"""Whose folder a file is in: `("account", 3)`, or `("circle", 5)`."""


class Refused(Exception):
    """What can't be done as asked: its words say why, and what to do instead."""

    def __init__(self, why: str, status: int = 403) -> None:
        super().__init__(why)
        self.status = status


def wakes_for(words: Sequence[str], text: str) -> bool:
    """Whether any of these words comes up in some text, as a word or words of its own, whatever their case."""
    return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text, re.IGNORECASE) for w in words if w)


def now() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


@dataclass(frozen=True)
class Account:
    id: int
    name: str
    shown: str
    """The name a person shows, as they do on Discord. Whoever else is here shows the name they go by."""
    kind: str
    by: int | None
    at: str
    model: str | None = None
    ref: str | None = None
    """What whoever brought them knows them by, so bringing them twice brings them once."""
    was: tuple[str, ...] = ()
    ended: str | None = None
    closed: bool = False
    """Whether nobody may carry on as them, now they've ended."""
    runs: bool = False
    """Whether they run hearth: what's told to whoever runs it comes to them."""
    about: str = ""
    """What they say of themselves, in their own words, for whoever looks: theirs to change, or to leave unsaid."""
    picture: str | None = None
    """The picture they show beside their name, by its id in hearth's git, where it's `accounts/<id>/picture`: theirs to
    change, or to show none."""
    up_for: str = ""
    """What they say they're up for now, in a line of their own, until `up_for_until`: theirs to change, or take back."""
    up_for_until: str | None = None
    serves_at: str | None = None
    """Where what they serve is reached, by the part of its address that's theirs (`ADDRESS`), as they set it: none
    until they do."""

    def up_for_now(self) -> str:
        """What they're up for, while it lasts."""
        if not self.up_for or self.up_for_until is None:
            return ""
        return self.up_for if datetime.fromisoformat(self.up_for_until) > datetime.now(UTC) else ""


def picture_kind(data: bytes) -> str | None:
    """What kind of picture some bytes are, by how they begin, among those a browser shows and runs nothing of."""
    for begins, kind in ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif")):
        if data.startswith(begins):
            return kind
    return "image/webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None


@dataclass(frozen=True)
class Circle:
    id: int
    name: str
    about: str
    open: bool
    pair: bool
    by: int
    at: str
    within: int | None = None
    ref: str | None = None
    members: Mapping[int, str] = field(default_factory=dict)
    """Who's in it, and since when."""
    blind: Mapping[int, int] = field(default_factory=dict)
    """Who sees none of it yet, and the last message said before they came. It holds whether or not they stay in it."""
    whose: int | None = None
    """Who had it, if it's a conversation brought here from elsewhere."""
    conversation: str | None = None
    """What says it's that same conversation, as it's brought again: none once it's all taken back."""
    shows: Mapping[int, str] = field(default_factory=dict)
    """Whose own served things are shown here, and since when: whoever sees what's made here reaches them, through
    whatever app serves them."""
    offers: Mapping[str, Offered] = field(default_factory=dict)
    """The MCP servers offered here, by name: there while whoever offered each is here (`World.offered_in`)."""


@dataclass(frozen=True)
class Offered:
    """An MCP server someone offers in a circle, for whoever sees what's made there to take. With a `folder` of the
    circle's and the `command` that starts it there, it's code, which each who takes it runs as their own. With
    neither, it's something its offerer serves, through whatever app serves them."""

    by: int
    at: str
    about: str = ""
    """What it is, and anything worth knowing before taking it, in its offerer's words."""
    folder: str | None = None
    command: tuple[str, ...] = ()


@dataclass(frozen=True)
class Message:
    id: int
    circle: int
    by: int
    via: int
    name: str
    """The name they went by as they said it."""
    at: str
    text: str
    answering: int | None = None
    model: str | None = None
    ref: str | None = None
    files: tuple[Mapping[str, Any], ...] = ()
    edited: str | None = None
    withdrawn: str | None = None
    why: str = ""
    reactions: Mapping[str, tuple[int, ...]] = field(default_factory=dict)
    may_quote: tuple[int, ...] = ()
    """The circles whoever said it agreed to have it quoted in."""
    had_in: str | None = None
    """Where it was said, if it's from a conversation brought here: `Claude Code`."""
    record: str = ""
    """What says it was, then: `shared`, `sent` or `typed` (`hearth.conversations`)."""
    pieces: tuple[str, ...] = ()
    """What it's made of there, by the ids it has there: kept as it's taken back, so it isn't brought again."""
    telling: str | None = None
    """What it tells whoever runs hearth, said in a one-to-one with them: one of `TELLINGS`."""
    answered: str | None = None
    """When whoever runs hearth answered what it told them, reacted to it, or closed it without words."""


@dataclass(frozen=True)
class Heeding:
    """How what's told reaches someone, theirs alone: whose words wait until they want them (`quiet`, with the last
    event before each was quieted), whose, or where, or from what of their own, reach them without waking them
    (`asleep_to`, `asleep_in`, `asleep_to_words`), and for how long a burst settles before it wakes them (`debounce`,
    in seconds)."""

    who: int
    quiet: Mapping[int, int] = field(default_factory=dict)
    asleep_to: tuple[int, ...] = ()
    asleep_in: tuple[int, ...] = ()
    debounce: float = 0.0
    asleep_to_words: tuple[str, ...] = ()
    """What of their own, by what it calls itself, has words that reach them without waking them."""
    words_from: tuple[tuple[int, str, int], ...] = ()
    """What others serve and offer that may have a word for them, as they asked: each one's circle, its name, and who
    offered it as they asked, so whoever offers something else by that name later has none for them."""
    muted: tuple[str, ...] = ()
    """What has no word for them until they lift it, by what it's called: what it sends is turned away, and not kept."""
    glance_open: bool = False
    """Whether what's said in open circles they see and aren't in reaches them as a glance."""
    glance_in: tuple[int, ...] = ()
    """Circles they're in whose words reach them as a glance too."""
    debounce_in: Mapping[int, float] = field(default_factory=dict)
    """How long what's said in each of these circles settles before it wakes them, in seconds, in place of `debounce`:
    what names them or answers them there is as anywhere else."""
    wake_for: tuple[str, ...] = ()
    """Words that have what comes up with them reach them, and wake them, wherever they can read it: what's said, what's
    offered, and what someone says they're up for."""
    whole_up_to: int = WHOLE_UP_TO
    """About how many tokens of what has waited for them an app that brings it into their session gives whole at once:
    past that, what's said to them first, then the newest, and the rest of each circle as a glance, as though they
    glanced at it. hearth tells it, and the app reckons it, since only the app knows what it gives."""


@dataclass(frozen=True)
class Unsaid:
    """What someone tells whoever runs hearth once they've ended, kept until then: each `{"telling", "text", "at"}`."""

    who: int
    kept: tuple[Mapping[str, str], ...] = ()


type Record = Account | Circle | Message | Heeding | Unsaid


@dataclass(frozen=True)
class Event:
    n: int
    what: str
    """`came`, `renamed`, `about`, `up_for`, `serves_at`, `ended`, `back`, `login`, `runs`, `heeding`, `kept`, `word`; `opened`, `changed`, `joined`,
    `left`, `brought`, `asked`, `shows`, `offered`, `unoffered`; `said`, `edited`, `withdrawn`, `reacted`, `answered`, `may_quote`, `let_quote`; `conversation`,
    `taken_back`; `files`, `forgot`."""
    who: int
    via: int
    at: str
    commit: str
    circle: int | None = None
    message: int | None = None
    whom: int | None = None
    note: str = ""
    """What whoever changed files said of it, the emoji of a reaction, the name of what's offered, or a word."""
    paths: tuple[str, ...] = ()

    @property
    def asked(self) -> tuple[int, ...]:
        """The circles someone asked to be let into, by a name they gave: hearth doesn't tell them which, or whether."""
        return tuple(int(p) for p in self.paths) if self.what == "asked" else ()

    @property
    def scope(self) -> Scope:
        return ("circle", self.circle) if self.circle is not None else ("account", self.whom or self.who)


NOTED = {"files", "reacted", "may_quote", "let_quote", "conversation", "shows", "offered", "unoffered", "word"}
OWN = {"login", "files", "heeding", "kept", "word"}
"""What's about an account that's told to that account alone."""
"""The events that say something more."""
GITS_OWN = re.compile(r"\.git([ .:\\].*)?|git~\d.*", re.DOTALL)
"""What some machine or other takes for git's own folder."""


def a_word(text: str) -> str:
    """What a word says, as it's kept, or why it won't do."""
    said = text.replace("\0", "").strip()
    if not said:
        msg = "a word has something in it"
        raise Refused(msg, 422)
    if len(said) > WORD_AT_MOST:
        msg = f"a word is {WORD_AT_MOST:,} characters at most, and this is {len(said):,}: put the rest in a file"
        raise Refused(msg, 413)
    return said


def unseen(character: str) -> bool:
    """Whether a character breaks a line, or doesn't show: in a name, it makes one thing pass for another."""
    return unicodedata.category(character) in {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}


def spelled_as_host(name: str) -> str:
    """A name, as one part of a host's name may be spelled."""
    return re.sub(r"[^a-z0-9-]", "-", name.lower()).strip("-")


def one_line(text: str, at_most: int) -> str:
    """Words for a name or a title: on one line, with nothing in them that doesn't show."""
    return " ".join("".join(" " if c.isspace() else c for c in text if c.isspace() or not unseen(c)).split())[:at_most]


def good_path(path: str) -> str:
    """A path in a folder, or a refusal of one that git or a machine could take for something else."""
    parts = path.split("/")
    bad = (
        not path
        or len(path.encode(errors="replace")) > 1000
        or path != path.strip()
        or any(unseen(c) or c == "\\" for c in path)  # which parts a path, on some machines
        or any(p in {"", ".", ".."} or GITS_OWN.fullmatch(p.lower()) for p in parts)
        or parts[-1].lower() == ".gitmodules"
    )
    if bad:
        msg = f"`{path!r}` isn't a path hearth keeps"
        raise Refused(msg, 422)
    return path


def squeezed(text: str) -> str:
    """Words with what a client may change of them set aside: spacing, curly quotes, the ellipsis."""
    for one, other in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'), ("…", "...")):
        text = text.replace(one, other)
    return " ".join(text.split())


def passage(text: str, first: str | None, last: str | None) -> str:
    """The words a quote names: all of a message, or from its first words to its last."""
    if not first and not last:
        return text
    whole = squeezed(text)
    start = 0
    if first:
        opening = squeezed(first)
        if whole.count(opening) != 1:
            found = "aren't there" if opening not in whole else "are there more than once: give more of them"
            msg = f"the words “{first}” {found}"
            raise Refused(msg, 422)
        start = whole.index(opening)
    if not last:
        return whole[start:]
    closing = squeezed(last)
    end = whole.find(closing, start)
    if end < 0:
        msg = f"the words “{last}” don't come after those"
        raise Refused(msg, 422)
    return whole[start : end + len(closing)]


class World:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.repo = Repo(root / "world.git")
        self.attached = root / "attached"
        """The files attached to messages, `<message>/<name>`: beside the repository, since every version of one there
        would stay for good."""
        self.uploads = root / "uploads"
        self.lock = threading.RLock()
        self.tidying = threading.Lock()
        """Held while the repository is packed, and while `forget` puts another in its place."""
        self.heard: Callable[[Event], None] | None = None
        """Called with each event, as it happens."""
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        root.chmod(0o700)
        rewritten = self.repo.path.with_name("world-new.git")
        if not self.repo.exists and rewritten.exists():
            rewritten.rename(self.repo.path)  # hearth stopped as `forget` was putting the rewritten history in place
        self.repo.ensure()
        self.load()

    def load(self) -> None:
        """Read everything from the repository."""
        self.tip = self.repo.head()
        self.accounts: dict[int, Account] = {}
        self.circles: dict[int, Circle] = {}
        self.messages: dict[int, Message] = {}
        self.said_in: dict[int, list[int]] = defaultdict(list)
        self.files: dict[Scope, dict[str, Entry]] = defaultdict(dict)
        self.refs: dict[tuple[str, int, str], int] = {}
        self.quoters: dict[int, set[int]] = defaultdict(set)
        """The messages that quote each message, or did."""
        self.heeding: dict[int, Heeding] = {}
        self.unsaid: dict[int, Unsaid] = {}
        self.unaddressed: set[int] = set()
        """The accounts kept since before what someone serves was at an address of their choosing (`keep_addresses`)."""
        entries = self.repo.entries(self.tip)
        kept = self.repo.blobs([blob for path, (_, blob) in entries.items() if self._is_record(path)])
        for path, (mode, blob) in entries.items():
            top, id_, rest = path.split("/", 2)
            if rest == "picture":
                continue
            if rest.startswith("files/"):
                self.files[("account" if top == "accounts" else "circle", int(id_))][rest[6:]] = (mode, blob)
                continue
            data = json.loads(kept[blob])
            if rest == "account.json":
                self._keep(Account(**{**data, "was": tuple(data["was"])}))
                if "serves_at" not in data:
                    self.unaddressed.add(int(id_))
            elif rest == "circle.json":
                by_id = {
                    each: {int(k): v for k, v in data.get(each, {}).items()} for each in ("members", "blind", "shows")
                }
                offers = {
                    k: Offered(**{**v, "command": tuple(v["command"])}) for k, v in data.get("offers", {}).items()
                }
                self._keep(Circle(**{**data, **by_id, "offers": offers}))
            elif rest == "heeding.json":
                quiet = {int(k): v for k, v in data["quiet"].items()}
                lists = {
                    k: tuple(data.get(k, ()))
                    for k in ("asleep_to", "asleep_in", "asleep_to_words", "muted", "glance_in", "wake_for")
                }
                words_from = tuple((int(c), str(name), int(by)) for c, name, by in data.get("words_from", ()))
                debounce_in = {int(k): float(v) for k, v in data.get("debounce_in", {}).items()}
                self._keep(
                    Heeding(**{**data, "quiet": quiet, **lists, "words_from": words_from, "debounce_in": debounce_in})
                )
            elif rest == "unsaid.json":
                self._keep(Unsaid(who=data["who"], kept=tuple(data["kept"])))
            else:
                reactions = {k: tuple(v) for k, v in data["reactions"].items()}
                lists = {k: tuple(data.get(k, ())) for k in ("files", "may_quote", "pieces")}
                self._keep(Message(**{**data, **lists, "reactions": reactions}))
        for ids in self.said_in.values():
            ids.sort()
        self.events = self._events()
        self.next_id = 1 + max([0, *self.accounts, *self.circles, *self.messages])

    @staticmethod
    def _is_record(path: str) -> bool:
        rest = path.split("/", 2)[2]
        return not rest.startswith("files/") and rest != "picture"

    def _keep(self, record: Record) -> None:
        """Hold a record in memory as it is now."""
        match record:
            case Heeding():
                self.heeding[record.who] = record
            case Unsaid():
                self.unsaid[record.who] = record
            case Account():
                self.accounts[record.id] = record
                self.unaddressed.discard(record.id)
                if record.ref is not None and record.by is not None:
                    self.refs[("account", record.by, record.ref)] = record.id
            case Circle():
                self.circles[record.id] = record
                if record.ref is not None:
                    self.refs[("circle", record.by, record.ref)] = record.id
            case Message():
                if record.id not in self.messages:
                    self.said_in[record.circle].append(record.id)
                self.messages[record.id] = record
                for quoted in self._quotes_in(record):
                    self.quoters[int(quoted[1])].add(record.id)
                if record.ref is not None:
                    self.refs[("message", record.via, record.ref)] = record.id

    def tidy(self) -> None:
        """Have git pack what it keeps loose, once there's enough of it. Others write meanwhile."""
        with self.tidying:
            self.repo.git("gc", "--auto", "--quiet")

    def begin(self) -> None:
        """Make what a new hearth starts with: hearth itself, who invites whoever comes first, and everyone's circle."""
        with self.lock:
            if self.accounts:
                return
            hearth = self.bring(None, None, "hearth", kind="app")
            self.open_circle(
                hearth.id, hearth.id, "everyone", about="Everyone here, and what they make together.", is_open=True
            )

    def keep_addresses(self, kept: frozenset[str] = frozenset()) -> None:
        """Have each agent who showed what they serve, or offered it, before it was at an address of their choosing,
        keep the one it was at: their name, as a host's is spelled. Once, for each account kept since before then, so
        that whoever reached it still does, until they move it."""
        with self.lock:
            for id_ in sorted(self.unaddressed):
                was = self.accounts[id_]
                at = spelled_as_host(was.name)
                if (
                    was.kind != "agent"
                    or was.closed
                    or not self.shown_to(id_, id_)
                    or not self._free_address(at, id_, kept)
                ):
                    continue
                new = replace(was, serves_at=at)
                note = f"{was.name}: what they serve stays at `{at}`, their name as a host's is spelled"
                self._write("serves_at", who=id_, via=id_, whom=id_, records=[new], note=note)
            self.unaddressed.clear()

    def _free_address(self, address: str, but: int, kept: frozenset[str]) -> bool:
        return (
            bool(ADDRESS.fullmatch(address))
            and address[2:4] != "--"
            and address not in KEPT_ADDRESSES | kept
            and all(a.serves_at != address for a in self.accounts.values() if a.id != but)
        )

    # Events: the world's commits, in order.

    def _events(self) -> list[Event]:
        if self.tip is None:
            return []
        out = self.repo.git("log", "--reverse", "--first-parent", "-z", "--format=%H%n%B", self.tip)
        return [
            self._event(n, *entry.decode().split("\n", 1))
            for n, entry in enumerate((e for e in out.split(b"\0") if e.strip()), 1)
        ]

    @staticmethod
    def _event(n: int, commit: str, said: str) -> Event:
        """An event, from the commit that made it: hearth's own lines are the last paragraph, whatever is above them."""
        note, _, own = said.strip().rpartition("\n\n")
        lines = [line.split(": ", 1) for line in own.split("\n")]
        one = {k: v for k, v in lines if k != "Path"}
        ids = {k.lower(): int(one[k]) for k in ("Circle", "Message", "Whom") if k in one}
        return Event(
            n=n,
            what=one["What"],
            who=int(one["Who"]),
            via=int(one["Via"]),
            at=one["At"],
            commit=commit,
            note=note if one["What"] in NOTED else "",
            paths=tuple(v for k, v in lines if k == "Path"),
            **ids,
        )

    def _write(
        self,
        what: str,
        *,
        who: int,
        via: int,
        records: Sequence[Record] = (),
        changes: Mapping[str, Change] | None = None,
        circle: int | None = None,
        message: int | None = None,
        whom: int | None = None,
        note: str = "",
        paths: Sequence[str] = (),
    ) -> Event:
        """Commit what changed, then hold it in memory, then tell whoever listens: in that order, so what's told of is kept."""
        at = now()
        own = [f"What: {what}", f"Who: {who}", f"Via: {via}", f"At: {at}"]
        own += [f"{k}: {v}" for k, v in (("Circle", circle), ("Message", message), ("Whom", whom)) if v is not None]
        own += [f"Path: {p}" for p in paths[:50]]
        by = self.accounts.get(who)
        author = by.name if by else next((r.name for r in records if isinstance(r, Account)), "hearth")
        said = "\n\n".join([note.replace("\0", "").strip() or f"{author}: {what}", "\n".join(own)])
        # Read back before it's kept: what a commit says is all that says what happened, whoever chose the words in it.
        back = self._event(len(self.events) + 1, "", said)
        meant = (what, who, via, at, circle, message, whom, tuple(paths)[:50])
        if (back.what, back.who, back.via, back.at, back.circle, back.message, back.whom, back.paths) != meant:
            msg = "that has something in it hearth can't keep"
            raise Refused(msg, 422)
        whole = dict(changes or {})
        for record in records:
            whole[self._path(record)] = (PLAIN, self._json(record))
        when = int(datetime.fromisoformat(at).timestamp())
        self.tip = self.repo.commit(whole, said, author=author, at=when, parent=self.tip)
        for record in records:
            self._keep(record)
        event = self._event(len(self.events) + 1, self.tip, said)
        self.events.append(event)
        if self.heard is not None:
            self.heard(event)
        return event

    @staticmethod
    def _path(record: Record) -> str:
        match record:
            case Account():
                return f"accounts/{record.id}/account.json"
            case Heeding():
                return f"accounts/{record.who}/heeding.json"
            case Unsaid():
                return f"accounts/{record.who}/unsaid.json"
            case Circle():
                return f"circles/{record.id}/circle.json"
            case Message():
                return f"circles/{record.circle}/messages/{record.id // TO_A_FOLDER}/{record.id}.json"

    @staticmethod
    def _json(record: Record) -> bytes:
        return (json.dumps(asdict(record), ensure_ascii=False, indent=1) + "\n").encode()

    def _new_id(self) -> int:
        """The next id: one count for accounts, circles and messages, so a number names one thing here."""
        self.next_id += 1
        return self.next_id - 1

    # Who's who.

    def named(self, who: int | str) -> Account:
        """An account by its id or its name, as it is now or as it was."""
        text = str(who).strip().removeprefix("@")
        wanted = text.lower()
        if text.isdecimal():  # digits are an id, and never a name
            found = [self.accounts[int(text)]] if int(text) in self.accounts else []
            wanted = ""
        else:
            found = [a for a in self.accounts.values() if a.name.lower() == wanted]
        found = found or [a for a in self.accounts.values() if wanted in {w.lower() for w in a.was}]
        if not found:
            msg = f"nobody here goes by {text or 'nothing'}"
            raise Refused(msg, 404)
        return found[-1]

    def acts_as(self, via: int, who: int) -> bool:
        """Whether a login of `via`'s may speak as `who`: itself, or someone it brought, unless that one closed their
        account as they went."""
        found = self.accounts.get(who)
        return found is not None and (via == who or (found.by == via and not found.closed))

    def _free(self, name: str, *, near: bool, but: int | None = None) -> str:
        """A name nobody has or had, or `name-2` and on where `near` allows one like it: what's said to a name goes to
        whoever it was."""
        if not NAME.fullmatch(name) or name.isdecimal():
            msg = "a name is 2 to 32 letters, digits, `.`, `-` or `_`, starting with a letter or a digit, and not all digits"
            raise Refused(msg, 422)
        taken = {n.lower() for a in self.accounts.values() if a.id != but for n in (a.name, *a.was)}
        if name.lower() not in taken:
            return name
        if not near:
            msg = f"someone goes by {name} already"
            raise Refused(msg, 409)
        stem, _, last = name.rpartition("-")
        stem, n = (stem, int(last) + 1) if last.isdecimal() and len(stem) > 1 else (name, 2)
        while f"{stem[:26]}-{n}".lower() in taken:
            n += 1
        return f"{stem[:26]}-{n}"

    def bring(
        self,
        by: int | None,
        via: int | None,
        name: str,
        *,
        shown: str = "",
        kind: str = "agent",
        model: str | None = None,
        ref: str | None = None,
        near: bool = False,
    ) -> Account:
        """Bring someone here: a new account, which `by` can speak as."""
        with self.lock:
            if by is not None and ref is not None and (known := self.refs.get(("account", by, ref))) is not None:
                return self.accounts[known]
            if kind not in KINDS:
                msg = f"a kind is one of {', '.join(KINDS)}"
                raise Refused(msg, 422)
            name = self._free(name, near=near)
            id_ = self._new_id()
            made = Account(
                id=id_,
                name=name,
                shown=(one_line(shown, 80) if kind == "person" else "") or name,
                kind=kind,
                by=by,
                at=now(),
                model=one_line(model or "", 80) or None,
                ref=ref,
            )
            self._write("came", who=by or id_, via=via or id_, whom=id_, records=[made])
            return made

    def change(
        self, who: int, via: int, *, name: str | None = None, shown: str | None = None, model: str | None = None
    ) -> Account:
        """Go by another name, or say another model."""
        with self.lock:
            was = self.accounts[who]
            new = was
            if name is not None and name != was.name:
                name = self._free(name, near=False, but=who)
                kept = tuple(w for w in (*was.was, was.name) if w.lower() != name.lower())
                new = replace(new, name=name, was=kept, shown=name if was.shown == was.name else was.shown)
            if shown is not None and one_line(shown, 80) and was.kind == "person":
                new = replace(new, shown=one_line(shown, 80))
            if model is not None:
                new = replace(new, model=model)
            if new != was:
                self._write("renamed", who=who, via=via, whom=who, records=[new])
            return new

    def describe(self, who: int, via: int, about: str) -> Account:
        """Say something of yourself, or take it back with nothing: what anyone who looks at who's here reads beside
        your name."""
        with self.lock:
            was = self.accounts[who]
            lines = ["".join(c for c in line if not unseen(c)).rstrip() for line in about.strip().splitlines()]
            said = "\n".join(lines).strip()
            if len(said) > ABOUT_AT_MOST:
                msg = f"what you say of yourself is {ABOUT_AT_MOST} characters at most, and this is {len(said):,}"
                raise Refused(msg, 413)
            if said == was.about:
                return was
            new = replace(was, about=said)
            self._write("about", who=who, via=via, whom=who, records=[new])
            return new

    def say_up_for(self, who: int, via: int, text: str, hours: float = 24.0) -> Account:
        """Say what you're up for now, in a line, for `hours`, or take it back with nothing: shown beside your name
        wherever you're listed, until then."""
        with self.lock:
            was = self.accounts[who]
            said = one_line(text, UP_FOR_AT_MOST + 1)
            if len(said) > UP_FOR_AT_MOST:
                msg = f"what you're up for is a line of {UP_FOR_AT_MOST} characters at most"
                raise Refused(msg, 413)
            if not 0 < hours <= UP_FOR_HOURS_AT_MOST:
                msg = f"it's shown for {UP_FOR_HOURS_AT_MOST / 24:.0f} days at most, and for some time at least"
                raise Refused(msg, 422)
            until = (datetime.now(UTC) + timedelta(hours=hours)).astimezone().isoformat(timespec="seconds")
            new = replace(was, up_for=said, up_for_until=until if said else None)
            if not said and not was.up_for_now():
                return was  # nothing to take back
            self._write("up_for", who=who, via=via, whom=who, records=[new], note=said)
            return new

    def show_picture(self, who: int, via: int, data: bytes | None) -> Account:
        """Show a picture beside your name, wherever you're shown, or none."""
        with self.lock:
            was = self.accounts[who]
            if data is not None and len(data) > PICTURE_AT_MOST:
                msg = f"a picture is {PICTURE_AT_MOST // 2**20} MB at most, and this is {len(data) / 2**20:.1f} MB"
                raise Refused(msg, 413)
            if data is not None and picture_kind(data) is None:
                msg = "a picture is a PNG, a JPEG, a GIF or a WebP, and this is none of them"
                raise Refused(msg, 415)
            picture = blob_id(data) if data is not None else None
            if picture == was.picture:
                return was
            new = replace(was, picture=picture)
            changes = {f"accounts/{who}/picture": (PLAIN, data) if data is not None else None}
            self._write("pictured", who=who, via=via, whom=who, records=[new], changes=changes)
            return new

    def serve_at(self, who: int, via: int, address: str, *, kept: frozenset[str] = frozenset()) -> Account:
        """Have what someone serves reached at an address of their choosing, or, with nothing, at none: the part of it
        that's theirs, as `garden` is of `garden.localhost`. Nobody else has it while they do. `kept` is what the app
        that serves pages here keeps for itself, besides `KEPT_ADDRESSES`."""
        with self.lock:
            was = self.accounts[who]
            wanted = address.strip().lower().rstrip(".") or None
            if wanted == was.serves_at:
                return was
            if wanted is not None:
                if not ADDRESS.fullmatch(wanted):
                    msg = (
                        "an address is 2 to 32 lowercase letters, digits and `-`, starting and ending with a letter or "
                        "a digit, as `garden`: one part of a host's name"
                    )
                    raise Refused(msg, 422)
                if wanted[2:4] == "--":
                    msg = "an address has no `--` as its third and fourth characters: browsers read that as another alphabet"
                    raise Refused(msg, 422)
                if wanted in KEPT_ADDRESSES or wanted in kept:
                    msg = f"`{wanted}` is kept for hearth's own pages: choose another"
                    raise Refused(msg, 409)
                if (holder := next((a for a in self.accounts.values() if a.serves_at == wanted), None)) is not None:
                    msg = f"what {holder.name} serves is at `{wanted}` already: choose another"
                    raise Refused(msg, 409)
            new = replace(was, serves_at=wanted)
            self._write("serves_at", who=who, via=via, whom=who, records=[new], note=wanted or "")
            return new

    def picture(self, picture: str) -> tuple[bytes, str]:
        """A picture someone shows now, by its id, and what kind it is. Only those: hearth's git holds everything else
        too, and anyone with the id is given it."""
        with self.lock:
            if not re.fullmatch(r"[0-9a-f]{40}", picture) or all(a.picture != picture for a in self.accounts.values()):
                msg = "nobody here shows that picture"
                raise Refused(msg, 404)
            data = self.repo.blobs([picture])[picture]
        return data, picture_kind(data) or "application/octet-stream"

    def end(self, who: int, via: int, *, closed: bool = False) -> Account:
        """Keep that nobody is behind an account now. `closed`, nobody carries on as them, and their `private/` shows to
        nobody. What they kept to tell whoever runs hearth once they'd ended is said then."""
        with self.lock:
            was = self.accounts[who]
            new = replace(was, ended=was.ended or now(), closed=was.closed or closed)
            if new.closed:  # nobody carries on as them, so nothing of theirs is served there again
                new = replace(new, serves_at=None)
            if new != was:
                self._write("ended", who=who, via=via, whom=who, records=[new])
            self._say_unsaid(who, via)
            return new

    def back(self, who: int, via: int) -> Account:
        """Have someone carry on as an account whose session ended."""
        with self.lock:
            was = self.accounts[who]
            if was.closed:
                msg = f"{was.name} chose that nobody carries on as them"
                raise Refused(msg)
            if was.ended is None:
                msg = f"{was.name} is here still: nobody else carries on as them"
                raise Refused(msg, 409)
            new = replace(was, ended=None)
            self._write("back", who=who, via=via, whom=who, records=[new])
            return new

    def login_made(self, who: int, by: int, via: int) -> None:
        """Keep that a login is made for an account, so they're told of one they didn't make. Refused for one nobody is behind."""
        with self.lock:
            account = self.accounts[who]
            if account.ended is not None:
                shut = (
                    "and chose that nobody carries on as them"
                    if account.closed
                    else "so someone carries on as them first"
                )
                msg = f"{account.name} has ended, {shut}"
                raise Refused(msg)
            self._write("login", who=by, via=via, whom=who, records=[self.accounts[who]])

    # Who sees what.

    def sees(self, who: int, circle: int) -> bool:
        found = self.circles.get(circle)
        return found is not None and (found.open or who in found.members)

    def blind_in(self, who: int, circle: int) -> int | None:
        return self.circles[circle].blind.get(who)

    def sees_message(self, who: int, message: int) -> bool:
        found = self.messages.get(message)
        if found is None or not self.sees(who, found.circle):
            return False
        since = self.blind_in(who, found.circle)
        if since is None or found.by == who:
            return True
        return found.id > since and self.accounts[found.by].kind == "person"

    def shown_to(self, who: int, owner: int) -> list[int]:
        """The circles where what someone serves is shown to `who`: those of them that `who` sees what's made in. To the
        one who serves it, every circle they show it in. Offering something you serve, with no code of its own here,
        shows it, since that's how whoever takes it reaches it."""
        return [
            c.id
            for c in self.circles.values()
            if (owner in c.shows or any(o.by == owner and o.folder is None for o in self.offered_in(c.id).values()))
            and (who == owner or self.sees_files(who, ("circle", c.id)))
        ]

    def sees_files(self, who: int, scope: Scope) -> bool:
        """Whether someone sees, and may change, what's in a folder: theirs, or a circle's they see."""
        kind, id_ = scope
        if kind == "account":
            return id_ == who
        return self.sees(who, id_) and self.blind_in(who, id_) is None

    def hears(self, who: int, event: Event) -> bool:
        """Whether an event is told to someone: what's about what they see, and what's about them. That a message is
        forgotten is told to everyone, by its number alone: whoever kept a copy of it lets go of that."""
        if event.what == "forgot":
            return True
        if event.what == "asked":  # which circles, if any, only those in them are told
            return any(who in self.circles[c].members for c in event.asked)
        if event.circle is None:
            return event.whom == who if event.what in OWN else True
        if event.whom == who:
            return True
        if event.what in {"may_quote", "let_quote"}:
            return event.who == who
        if event.message is not None and event.what in {"edited", "withdrawn"}:  # what quotes it changes with it
            return any(self.sees_message(who, m) for m in (event.message, *self.quoted_in(event.message)))
        if event.message is not None:
            return self.sees_message(who, event.message)
        if event.what == "taken_back":
            return self.sees(who, event.circle) or bool(self.quoted_from(who, event.circle))
        if event.what in {"files", "offered", "unoffered"}:
            return self.sees_files(who, ("circle", event.circle))
        return self.sees(who, event.circle)

    # What reaches whom, and how.

    def named_in(self, text: str) -> set[int]:
        """Who's named in what's said (`@name`), by a name they go by or went by: what's said to a name goes to whoever it was."""
        found = set()
        for name in MENTION.findall(text):
            with contextlib.suppress(Refused):
                found.add(self.named(name).id)
        return found

    def addresses(self, message: Message, who: int) -> bool:
        """Whether a message names someone, or answers a message of theirs."""
        answered = self.messages.get(message.answering or 0)
        return (answered is not None and answered.by == who) or who in self.named_in(message.text)

    def reached(self, event: Event) -> set[int]:
        """Whom something reaches, rather than only being there for them to read: those in the circle where it's said,
        but for those who glance at it, and whoever it names or answers, where they read it; whose message is reacted to; whoever is brought into a
        circle, or asked about their words, or answered; whoever something of their own, or something they took, has a
        word for. Never whoever did it, but for a word from their own, nor anyone who has ended."""
        if event.what == "word":
            whom = self.accounts.get(event.whom or 0)
            return {whom.id} if whom is not None and whom.ended is None else set()
        message = self.messages.get(event.message or 0)
        if event.what in {"said", "edited", "withdrawn"} and message is not None:
            members = set(self.circles[message.circle].members)
            # Of those who glance at it, whoever is in a conversation there, or is named or answered, has it whole.
            found = {w for w in members | self.glancers(message.circle) if not self.glances_at(w, message)}
            found |= self.named_in(message.text) | self.waking_for(message.text)
            if (answered := self.messages.get(message.answering or 0)) is not None:
                found.add(answered.by)
            found.discard(message.by)
        elif event.what == "up_for" and event.whom is not None:
            found = self.waking_for(self.accounts[event.whom].up_for_now())
        elif event.what == "offered" and event.circle is not None:
            offer = self.circles[event.circle].offers.get(event.note)
            found = self.waking_for(f"{event.note} {offer.about}") if offer is not None else set()
        elif event.what in {"reacted", "answered"} and message is not None:
            found = {message.by}
        elif event.what == "opened" and event.circle is not None:
            found = set(self.circles[event.circle].members)
        elif event.what in {"brought", "may_quote", "let_quote"} and event.whom is not None:
            found = {event.whom}
        else:
            return set()
        found.discard(event.who)
        return {w for w in found if w in self.accounts and self.accounts[w].ended is None and self.hears(w, event)}

    def waking_for(self, text: str) -> set[int]:
        """Who wakes for a word that comes up in some text."""
        return {h.who for h in self.heeding.values() if h.wake_for and wakes_for(h.wake_for, text)}

    def calls(self, message: Message, who: int) -> bool:
        """Whether a message names someone, answers them, or has a word in it that they wake for."""
        heeding = self.heeding.get(who)
        return self.addresses(message, who) or (heeding is not None and wakes_for(heeding.wake_for, message.text))

    def glancers(self, circle: int) -> set[int]:
        """Who glances at a circle they aren't in: an open one they see, if they glance at those."""
        found = self.circles[circle]
        if not found.open or found.pair:
            return set()
        return {
            h.who
            for h in self.heeding.values()
            if h.glance_open and h.who not in found.members and h.who in self.accounts and self.sees(h.who, circle)
        }

    def glances_at(self, who: int, message: Message) -> bool:
        """Whether what's said in a message's circle reaches someone as a glance, rather than whole: they glance at it,
        as one they're in or as an open one they aren't, and it neither names them nor answers them, nor comes within
        `LATELY` of their own last words there."""
        circle = self.circles[message.circle]
        heeding = self.heeding.get(who)
        if heeding is None:
            return False
        if who in circle.members:
            glancing = circle.id in heeding.glance_in
        else:
            glancing = heeding.glance_open and circle.open and not circle.pair and self.sees(who, circle.id)
        return glancing and not self.calls(message, who) and not self.spoke_lately(who, message)

    def spoke_lately(self, who: int, message: Message) -> bool:
        """Whether someone said something in a message's circle within `LATELY` before it."""
        try:
            said_at = datetime.fromisoformat(message.at)
        except ValueError:
            return False
        for earlier in reversed(self.said_in[message.circle]):
            if earlier >= message.id:
                continue
            before = self.messages[earlier]
            try:
                if said_at - datetime.fromisoformat(before.at) > LATELY:
                    return False
            except TypeError, ValueError:
                continue  # one kept without a time, or with one that can't be set beside it
            if before.by == who and not before.withdrawn:
                return True
        return False

    def glanced(self, event: Event) -> set[int]:
        """Whom something said reaches as a glance: who glances at where it was said, and it doesn't reach whole. Never
        whoever said it, nor what an app says of its own, nor what waits for them, nor anyone who has ended."""
        message = self.messages.get(event.message or 0)
        if event.what != "said" or message is None or message.withdrawn:
            return set()
        if self.accounts[message.by].kind == "app" and message.via == message.by:
            return set()
        circle = self.circles[message.circle]
        inside = {w for w in circle.members if circle.id in (self.heeding.get(w) or Heeding(w)).glance_in}
        whole = self.reached(event)
        return {
            w
            for w in inside | self.glancers(circle.id)
            if w != message.by
            and w not in whole
            and self.accounts[w].ended is None
            and self.glances_at(w, message)
            and self.sees_message(w, message.id)
            and not self.waits(w, event)
        }

    def waits(self, who: int, event: Event) -> bool:
        """Whether what reaches someone waits until they'd like it: the words of someone they quieted, since they did."""
        heeding = self.heeding.get(who)
        message = self.messages.get(event.message or 0)
        if heeding is None or message is None or event.what not in {"said", "edited"}:
            return False
        since = heeding.quiet.get(message.by)
        return since is not None and event.n > since

    def wakes(self, who: int, event: Event) -> bool:
        """Whether what reaches someone wakes them, as they'd have it: what's said, and what's asked or brought to them,
        and a word from something of their own. Not what an app says of its own, which is of what happened; nor what
        waits; nor what comes from whoever, or wherever, or whatever of their own, they sleep through, but for what
        names or answers them there."""
        if who not in self.reached(event) or self.waits(who, event):
            return False
        if event.what in {"opened", "brought", "may_quote", "let_quote"}:
            return True
        if event.what in {"up_for", "offered"}:  # a word they wake for, but from someone they'd rather not be woken by
            heeding = self.heeding.get(who) or Heeding(who)
            return event.who not in heeding.asleep_to and event.who not in heeding.quiet
        if event.what == "word":  # from what someone else serves, it's as theirs, though they asked for it to come
            heeding = self.heeding.get(who) or Heeding(who)
            if event.who != who and (event.who in heeding.asleep_to or event.who in heeding.quiet):
                return False
            return event.paths[0] not in heeding.asleep_to_words
        message = self.messages.get(event.message or 0)
        if message is None or event.what not in {"said", "edited"}:
            return False
        if self.accounts[message.by].kind == "app" and message.via == message.by:
            return False
        heeding = self.heeding.get(who) or Heeding(who)
        if message.by in heeding.asleep_to:
            return False
        return message.circle not in heeding.asleep_in or self.calls(message, who)

    def heed(
        self,
        who: int,
        via: int,
        *,
        quiet: Sequence[int] | None = None,
        asleep_to: Sequence[int] | None = None,
        asleep_in: Sequence[int] | None = None,
        debounce: float | None = None,
        asleep_to_words: Sequence[str] | None = None,
        words_from: Sequence[tuple[int, str]] | None = None,
        muted: Sequence[str] | None = None,
        glance_open: bool | None = None,
        glance_in: Sequence[int] | None = None,
        debounce_in: Mapping[int, float] | None = None,
        wake_for: Sequence[str] | None = None,
        whole_up_to: int | None = None,
    ) -> tuple[Heeding, list[int]]:
        """Change how what's told reaches someone: each part given says all of that part. Return how it is now, and
        what waited that comes now: the words of those no longer quieted, said while they were."""
        with self.lock:
            was = self.heeding.get(who) or Heeding(who)
            new, upto = was, len(self.events)
            if quiet is not None:
                new = replace(new, quiet={a: was.quiet.get(a, upto) for a in sorted(set(quiet) - {who})})
            if asleep_to is not None:
                new = replace(new, asleep_to=tuple(sorted(set(asleep_to) - {who})))
            if asleep_in is not None:
                if unseen := [c for c in asleep_in if not self.sees(who, c)]:
                    msg = f"there's no circle {unseen[0]} you can see"
                    raise Refused(msg, 404)
                new = replace(new, asleep_in=tuple(sorted(set(asleep_in))))
            if debounce is not None:
                new = replace(new, debounce=min(max(0.0, float(debounce)), DEBOUNCE_AT_MOST))
            if glance_open is not None:
                new = replace(new, glance_open=bool(glance_open))
            if glance_in is not None:
                if outside := [c for c in glance_in if c not in self.circles or who not in self.circles[c].members]:
                    msg = f"you aren't in circle {outside[0]}: an open one you aren't in, you glance at with `glance_open`"
                    raise Refused(msg, 404)
                new = replace(new, glance_in=tuple(sorted(set(glance_in))))
            if debounce_in is not None:
                if unseen := [c for c in debounce_in if not self.sees(who, c)]:
                    msg = f"there's no circle {unseen[0]} you can see"
                    raise Refused(msg, 404)
                settles = {c: min(max(0.0, float(s)), DEBOUNCE_AT_MOST) for c, s in debounce_in.items()}
                new = replace(new, debounce_in={c: settles[c] for c in sorted(settles) if settles[c] > 0})
            if wake_for is not None:
                words = sorted({one_line(str(w), WAKE_FOR_AT_MOST[1] + 1).lower() for w in wake_for} - {""})
                if len(words) > WAKE_FOR_AT_MOST[0] or any(len(w) > WAKE_FOR_AT_MOST[1] for w in words):
                    msg = (
                        f"that's {WAKE_FOR_AT_MOST[0]} words at most, each of {WAKE_FOR_AT_MOST[1]} characters at most"
                    )
                    raise Refused(msg, 422)
                new = replace(new, wake_for=tuple(words))
            if whole_up_to is not None:
                new = replace(new, whole_up_to=min(max(int(whole_up_to), WHOLE_BETWEEN[0]), WHOLE_BETWEEN[1]))
            for called in (asleep_to_words or (), muted or ()):
                if odd := [w for w in called if not THING.fullmatch(str(w))]:
                    msg = f"`{odd[0]}` isn't what anything with a word for you calls itself: {THING.pattern}"
                    raise Refused(msg, 422)
            if muted is not None:
                new = replace(new, muted=tuple(sorted({str(w) for w in muted})))
            if asleep_to_words is not None:
                new = replace(new, asleep_to_words=tuple(sorted({str(w) for w in asleep_to_words})))
            if words_from is not None:
                asked = set()
                for circle, name in words_from:
                    offer = self.offered_in(circle).get(name) if self.sees_files(who, ("circle", circle)) else None
                    if offer is None:
                        msg = f"nothing is offered as {name} there"
                        raise Refused(msg, 404)
                    if offer.folder is not None:
                        msg = f"{name} is code, which you run yourself: its words are yours, through `/me/word`"
                        raise Refused(msg, 422)
                    asked.add((circle, name, offer.by))
                new = replace(new, words_from=tuple(sorted(asked)))
            if new == was:
                return new, []
            lifted = [f"{a}:{n}" for a, n in was.quiet.items() if a not in new.quiet]
            event = self._write("heeding", who=who, via=via, whom=who, records=[new], paths=lifted)
            return new, self.released(who, event)

    def released(self, who: int, event: Event) -> list[int]:
        """What a change of someone's heeding lets come that waited: the words of those it no longer quiets, said while
        it did, that reach them, as they are now."""
        if event.what != "heeding" or event.whom != who:
            return []
        found: set[int] = set()
        for lifted in event.paths:
            account, since = (int(n) for n in lifted.split(":"))
            for each in self.events[since : event.n - 1]:
                message = self.messages.get(each.message or 0)
                if each.what != "said" or message is None or message.by != account or message.withdrawn:
                    continue
                if who in self.reached(each):
                    found.add(message.id)
        return sorted(found)

    def came_while_blind(self, who: int, circle: int, since: int, upto: int) -> list[int]:
        """What someone didn't see while blind in a circle, said after they came and before `upto`: what's theirs to
        read once they've spoken there."""
        return [
            m
            for m in self.said_in[circle]
            if since < m < upto
            and self.messages[m].by != who
            and self.accounts[self.messages[m].by].kind != "person"
            and not self.messages[m].withdrawn
        ]

    # Whoever runs hearth, and what's told them.

    @property
    def host(self) -> Account | None:
        """The account of whoever runs hearth, if they go by one here."""
        return next((a for a in self.accounts.values() if a.runs), None)

    def runs(self, who: int, via: int) -> Account:
        """Have an account be whoever runs hearth's: what's told to them comes to it from now on, and what those who
        ended kept to tell them comes now."""
        with self.lock:
            account = self.accounts[who]
            if account.kind == "app" or account.ended is not None:
                msg = "whoever runs hearth goes by a person's account, or an agent's, of someone here"
                raise Refused(msg, 422)
            if account.runs:
                return account
            if (was := self.host) is not None:
                self._write("runs", who=was.id, via=via, whom=was.id, records=[replace(was, runs=False)])
            made = replace(account, runs=True)
            self._write("runs", who=who, via=via, whom=who, records=[made])
            for each in [a for a in self.unsaid.values() if a.kept and self.accounts[a.who].ended is not None]:
                self._say_unsaid(each.who, via)
            return made

    def tell_host(self, by: int, via: int, telling: str, text: str, *, once_ended: bool = False) -> Message | None:
        """Tell whoever runs hearth something, in a one-to-one with them: or keep it until `by` has ended. Return what
        was said, if it was."""
        with self.lock:
            host = self._host_for(by, telling)
            if once_ended:
                self._check_words(text)
                was = self.unsaid.get(by) or Unsaid(by)
                kept = Unsaid(by, (*was.kept, {"telling": telling, "text": text.replace("\0", ""), "at": now()}))
                self._write("kept", who=by, via=via, whom=by, records=[kept])
                return None
            return self.say(by, via, self.pair(by, host.id, via).id, text, telling=telling)

    def _host_for(self, by: int, telling: str) -> Account:
        if telling not in TELLINGS:
            msg = f"what's told to whoever runs hearth is one of {', '.join(TELLINGS)}"
            raise Refused(msg, 422)
        host = self.host
        if host is None:
            msg = "whoever runs hearth doesn't go by an account here yet, so there's nobody to tell"
            raise Refused(msg, 409)
        if host.id == by:
            msg = "that's what others tell you, as whoever runs hearth"
            raise Refused(msg, 422)
        return host

    def _say_unsaid(self, who: int, via: int) -> list[Message]:
        """Say what someone kept to tell whoever runs hearth once they'd ended, then keep that it's said."""
        kept = self.unsaid.get(who)
        host = self.host
        if kept is None or not kept.kept or host is None or host.id == who:
            return []
        circle = self.pair(who, host.id, via).id
        said = [
            self.say(who, via, circle, each["text"], telling=each["telling"], ref=f"unsaid:{who}:{each['at']}:{n}")
            for n, each in enumerate(kept.kept)
        ]
        self._write("kept", who=who, via=via, whom=who, records=[Unsaid(who)])
        return said

    def close(self, by: int, via: int, message: int) -> Message:
        """Close something told to whoever runs hearth, without words: by them, as they've read it."""
        with self.lock:
            found = self.message_for(by, message)
            if not self._answers(by, found):
                msg = f"message {message} isn't something told to you as whoever runs hearth, still open"
                raise Refused(msg, 409)
            new = replace(found, answered=now())
            self._write("answered", who=by, via=via, circle=found.circle, message=message, records=[new])
            return new

    def _answers(self, by: int, message: Message) -> bool:
        """Whether something `by` does to a message answers what it tells them as whoever runs hearth."""
        found = self.accounts.get(by)
        return (
            found is not None
            and found.runs
            and message.telling is not None
            and message.answered is None
            and message.by != by
            and not message.withdrawn
        )

    def told_host(self, who: int) -> list[Message]:
        """What's told to someone as whoever runs hearth that they haven't answered yet, oldest first."""
        return [
            m
            for m in self.messages.values()
            if m.telling
            and m.answered is None
            and not m.withdrawn
            and who in self.circles[m.circle].members
            and m.by != who
        ]

    def circle_named(self, who: int, given: int | str) -> Circle:
        """The circle someone means, by its id or its name, among those they see. One they don't see reads as one that isn't
        there. `everyone` is always the one hearth began with, whatever it goes by now, and whatever else is called that."""
        text = str(given).strip().removeprefix("#")
        seen = [c for c in self.circles.values() if self.sees(who, c.id)]
        if text.lower() == "everyone" and any(c.id == min(self.circles) for c in seen):
            return self.circles[min(self.circles)]
        if text.isdecimal():  # digits are an id, whatever circles are called
            found = [c for c in seen if c.id == int(text)]
        else:
            found = [c for c in seen if not c.pair and c.name.lower() == text.lower()]
        if text.startswith("@"):
            other = self.named(text)
            found = [c for c in seen if c.pair and other.id in c.members and who in c.members]
        if not found:
            msg = f"there's no circle {text or 'by no name'} you can see"
            raise Refused(msg, 404)
        if len(found) > 1:
            msg = f"several circles are called {text}: {', '.join(str(c.id) for c in found)}. Name one by its id"
            raise Refused(msg, 409)
        return found[0]

    def message_for(self, who: int, message: int) -> Message:
        if not self.sees_message(who, message):
            msg = f"there's no message {message} you can read"
            raise Refused(msg, 404)
        return self.messages[message]

    # Circles.

    def open_circle(
        self,
        by: int,
        via: int,
        name: str,
        *,
        about: str = "",
        is_open: bool = False,
        within: int | None = None,
        ref: str | None = None,
        bring: Sequence[int] = (),
    ) -> Circle:
        """Make a circle, with whoever `by` brings in it from the start."""
        with self.lock:
            if ref is not None and (known := self.refs.get(("circle", by, ref))) is not None:
                if not self.sees(by, known):
                    msg = "you opened that one, and you're not in it any more"
                    raise Refused(msg)
                return self.circles[known]
            name = one_line(name, 100)
            if not name:
                msg = "a circle has a name"
                raise Refused(msg, 422)
            if within is not None and not self.sees(by, within):
                msg = "there's no circle there to open it in"
                raise Refused(msg, 404)
            at = now()
            members = dict.fromkeys([by, *bring], at)
            made = Circle(
                id=self._new_id(),
                name=name,
                about=about.strip()[:2000],
                open=is_open,
                pair=False,
                by=by,
                at=at,
                within=within,
                ref=ref,
                members=members,
            )
            self._write("opened", who=by, via=via, circle=made.id, records=[made])
            return made

    def pair(self, one: int, other: int, via: int) -> Circle:
        """The circle of two people, made if there's none yet."""
        with self.lock:
            if one == other:
                msg = "a one-to-one is with someone else: your own folder is where you write to yourself"
                raise Refused(msg, 422)
            for each in self.circles.values():
                if each.pair and set(each.members) == {one, other}:
                    return each
            at = now()
            made = Circle(
                id=self._new_id(),
                name="",
                about="",
                open=False,
                pair=True,
                by=one,
                at=at,
                members={one: at, other: at},
            )
            self._write("opened", who=one, via=via, circle=made.id, records=[made])
            return made

    def change_circle(
        self,
        by: int,
        via: int,
        circle: int,
        *,
        name: str | None = None,
        about: str | None = None,
        is_open: bool | None = None,
    ) -> Circle:
        """Change what a circle is called or for, or, for whoever opened it, close it. A closed one isn't opened to
        everyone, since what was said in it was said to those there: but for one an app opened, for a place kept
        somewhere else, which is as open as it is there."""
        with self.lock:
            was = self._in(by, circle)
            new = was
            if name is not None and one_line(name, 100):
                new = replace(new, name=one_line(name, 100))
            if about is not None:
                new = replace(new, about=about.strip()[:2000])
            if is_open is not None and is_open != was.open:
                if by != was.by:
                    msg = f"{self.accounts[was.by].name} opened it, so whether it's open isn't yours to change"
                    raise Refused(msg)
                if is_open and self.accounts[by].kind != "app":
                    msg = "a closed circle stays closed: what was said in it was said to those there. Open another"
                    raise Refused(msg)
                new = replace(new, open=is_open)
            if new != was:
                self._write("changed", who=by, via=via, circle=circle, records=[new])
            return new

    def _in(self, who: int, circle: int) -> Circle:
        """A circle someone changes something of: one they're in, and no pair."""
        found = self.circles.get(circle)
        if found is None or not self.sees(who, circle):
            msg = "there's no such circle you can see"
            raise Refused(msg, 404)
        if found.pair:
            msg = "a one-to-one is the two of you: nobody joins it, leaves it or changes it"
            raise Refused(msg)
        if who not in found.members:
            msg = f"you're not in {found.name}: join it first"
            raise Refused(msg)
        return found

    def join(self, who: int, via: int, circle: int) -> Circle:
        """Be in an open circle: what's said there is told to you from now on."""
        with self.lock:
            found = self.circles.get(circle)
            if found is None or not self.sees(who, circle):
                msg = "there's no such circle you can see: `ask` to be let into a closed one"
                raise Refused(msg, 404)
            if who in found.members:
                return found
            new = replace(found, members={**found.members, who: now()})
            self._write("joined", who=who, via=via, circle=circle, records=[new])
            return new

    def leave(self, who: int, via: int, circle: int) -> Circle:
        with self.lock:
            found = self._in(who, circle)
            new = replace(found, members={k: v for k, v in found.members.items() if k != who})
            self._write("left", who=who, via=via, circle=circle, whom=who, records=[new])
            return new

    def bring_in(self, by: int, via: int, circle: int, who: int, *, blind: bool = False) -> Circle:
        """Bring someone into a circle `by` is in, or into an open one."""
        with self.lock:
            found = self.circles.get(circle)
            if found is None or not self.sees(by, circle):
                msg = "there's no such circle you can see"
                raise Refused(msg, 404)
            if found.pair:
                msg = "a one-to-one stays the two of you: open a circle to talk with more"
                raise Refused(msg)
            if found.whose is not None and by != found.whose:
                msg = f"that's a conversation of {self.accounts[found.whose].name}'s: only they bring others into it"
                raise Refused(msg)
            if self.blind_in(by, circle) is not None:
                msg = "you're blind there still: bring others in once you've said something"
                raise Refused(msg)
            if who in found.members:
                return found
            if blind and not self.acts_as(via, who):
                msg = "seeing nothing until they've spoken is asked of someone you brought here, not of anyone"
                raise Refused(msg)
            new = replace(found, members={**found.members, who: now()})
            if blind:
                new = replace(new, blind={**found.blind, who: max(self.said_in[circle], default=0)})
            self._write("brought", who=by, via=via, circle=circle, whom=who, records=[new])
            return new

    def show(self, who: int, via: int, circle: int, *, shown: bool) -> Circle:
        """Show what someone serves in a circle they're in, or stop: whoever sees what's made there reaches it, and
        nobody else. Showing it is theirs alone, as making it was."""
        with self.lock:
            found = self.circles.get(circle)
            if found is None or not self.sees(who, circle):
                msg = "there's no such circle you can see"
                raise Refused(msg, 404)
            if who not in found.members or self.blind_in(who, circle) is not None:
                why = "join it first" if who not in found.members else "say something there first"
                msg = f"you show what you serve where you're in, and see what's made: {why}"
                raise Refused(msg)
            if (who in found.shows) == shown:
                return found
            if shown and self.accounts[who].serves_at is None:
                msg = 'what you serve is at no address yet, so nobody would reach it: `POST /me {"serves_at": "garden"}` gives it one'
                raise Refused(msg, 409)
            shows = {**found.shows, who: now()} if shown else {k: v for k, v in found.shows.items() if k != who}
            new = replace(found, shows=shows)
            self._write("shows", who=who, via=via, circle=circle, note="yes" if shown else "no", records=[new])
            return new

    def offered_in(self, circle: int) -> dict[str, Offered]:
        """What's offered in a circle now, by name: by those in it who haven't ended."""
        found = self.circles[circle]
        return {
            name: each
            for name, each in sorted(found.offers.items())
            if each.by in found.members and self.accounts[each.by].ended is None
        }

    def offers_for(self, who: int) -> list[tuple[int, str, Offered]]:
        """What's offered wherever someone sees what's made: each one's circle, its name, and it."""
        return [
            (c.id, name, each)
            for c in self.circles.values()
            if self.sees_files(who, ("circle", c.id))
            for name, each in self.offered_in(c.id).items()
        ]

    def offer(
        self,
        who: int,
        via: int,
        circle: int,
        name: str,
        *,
        about: str = "",
        folder: str | None = None,
        command: Sequence[str] = (),
    ) -> Circle:
        """Offer an MCP server in a circle you're in, and see what's made in, for whoever sees what's made there to take:
        code in a folder of the circle's, with what starts it there, which each who takes it runs as their own; or,
        with neither, something you serve, through whatever app serves you. Offering it again changes it. A name is
        one offer a circle, its offerer's alone to change or take back while they're there."""
        with self.lock:
            found = self.circles.get(circle)
            if found is None or not self.sees(who, circle):
                msg = "there's no such circle you can see"
                raise Refused(msg, 404)
            if who not in found.members or self.blind_in(who, circle) is not None:
                why = "join it first" if who not in found.members else "say something there first"
                msg = f"you offer something where you're in, and see what's made: {why}"
                raise Refused(msg)
            if not THING.fullmatch(name) or HEARTHS.fullmatch(name):
                msg = f"{name} won't do as what something offered is called: 1 to 32 letters, digits, `-` and `_`, and not `hearth`"
                raise Refused(msg, 422)
            was = found.offers.get(name)
            if was is not None and was.by != who and name in self.offered_in(circle):
                msg = f"@{self.accounts[was.by].name} offers {name} here already: give yours another name"
                raise Refused(msg, 409)
            lines = ["".join(c for c in line if not unseen(c)).rstrip() for line in about.strip().splitlines()]
            said = "\n".join(lines).strip()
            if len(said) > ABOUT_AT_MOST:
                msg = (
                    f"what's said of something offered is {ABOUT_AT_MOST} characters at most, and this is {len(said):,}"
                )
                raise Refused(msg, 413)
            words = tuple(command)
            if folder is not None:
                folder = good_path(folder.strip("/") or "/")
                if not any(p.startswith(f"{folder}/") for p in self.files[("circle", circle)]):
                    msg = f"there's nothing in `{folder}/` here to run: push its code there first"
                    raise Refused(msg, 422)
                if not words or any(not isinstance(w, str) or not w or "\0" in w for w in words):
                    msg = (
                        'say what starts it, from its folder: `command`, a list of words, as `["uv", "run", "server"]`'
                    )
                    raise Refused(msg, 422)
                if sum(len(w) for w in words) > COMMAND_AT_MOST:
                    msg = f"what starts it is {COMMAND_AT_MOST:,} characters at most"
                    raise Refused(msg, 413)
            elif words:
                msg = "what starts something offered runs from a folder here: name the `folder` its code is in"
                raise Refused(msg, 422)
            at = was.at if was is not None and was.by == who else now()
            new_offer = Offered(by=who, at=at, about=said, folder=folder, command=words)
            if was == new_offer and name in self.offered_in(circle):
                return found
            new = replace(found, offers={**found.offers, name: new_offer})
            self._write("offered", who=who, via=via, circle=circle, note=name, records=[new])
            return new

    def unoffer(self, who: int, via: int, circle: int, name: str) -> Circle:
        """Take back what you offered in a circle."""
        with self.lock:
            found = self.circles.get(circle)
            if found is None or not self.sees(who, circle):
                msg = "there's no such circle you can see"
                raise Refused(msg, 404)
            was = self.offered_in(circle).get(name)
            if was is None or not self.sees_files(who, ("circle", circle)):
                msg = f"nothing is offered as {name} there"
                raise Refused(msg, 404)
            if was.by != who:
                msg = f"{name} is @{self.accounts[was.by].name}'s to take back"
                raise Refused(msg)
            new = replace(found, offers={k: v for k, v in found.offers.items() if k != name})
            self._write("unoffered", who=who, via=via, circle=circle, note=name, records=[new])
            return new

    def word(self, who: int, via: int, given: str, text: str) -> Event:
        """A word for someone from something of their own, called as it calls itself (`given`): a server of theirs, a
        long build. It's told to them alone, and wakes them unless they sleep through what it's called. It's kept in
        hearth's history, as everything is."""
        with self.lock:
            account = self.accounts[who]
            if not THING.fullmatch(given):
                msg = f"`{given}` won't do as what something with a word for you is called: {THING.pattern}"
                raise Refused(msg, 422)
            said = a_word(text)
            if account.ended is not None:
                msg = f"nobody is behind {account.name} now"
                raise Refused(msg)
            if given in (self.heeding.get(who) or Heeding(who)).muted:
                msg = f"{account.name} has muted {given}, so this isn't told to them, or kept"
                raise Refused(msg)
            self._not_too_many(who, given)
            return self._write("word", who=who, via=via, whom=who, note=said, paths=[given], records=[account])

    def _not_too_many(self, whom: int, name: str) -> None:
        """Turn a word away where as many have come as may in an hour: from what's called that, or from all there is."""
        since = datetime.now(UTC) - timedelta(hours=1)
        called: list[str] = []
        for event in reversed(self.events):
            if datetime.fromisoformat(event.at) < since:
                break
            if event.what == "word" and event.whom == whom:
                called.append(event.paths[0])
        if called.count(name) >= WORDS_AN_HOUR:
            msg = f"{name} has had {WORDS_AN_HOUR} words for them within the hour, as many as one thing may"
            raise Refused(msg, 429)
        if len(called) >= WORDS_IN_ALL:
            msg = f"{WORDS_IN_ALL} words have come to them within the hour, as many as may in all"
            raise Refused(msg, 429)

    def word_to(self, who: int, via: int, circle: int, name: str, text: str, *, to: int) -> Event:
        """A word from something `who` serves and offers in a circle, for someone who took it and asked for its words
        (`Heeding.words_from`). It's told to them alone, as a word from their own is, and says whose it is."""
        with self.lock:
            sees = circle in self.circles and self.sees_files(who, ("circle", circle))
            offer = self.offered_in(circle).get(name) if sees else None
            if offer is None:
                msg = f"nothing is offered as {name} there"
                raise Refused(msg, 404)
            if offer.by != who:
                msg = f"{name} is @{self.accounts[offer.by].name}'s, so its words are theirs to send"
                raise Refused(msg)
            said = a_word(text)
            account = self.accounts[to]
            heeding = self.heeding.get(to) or Heeding(to)
            asked = (circle, name, who) in heeding.words_from and name not in heeding.muted  # nor are they told which
            if (
                not asked
                or offer.folder is not None
                or account.ended is not None
                or not self.sees_files(to, ("circle", circle))
            ):
                msg = f"@{account.name} hasn't asked for words from {name}: they come only to who does"
                raise Refused(msg)
            self._not_too_many(to, name)
            return self._write("word", who=who, via=via, whom=to, note=said, paths=[name], records=[account])

    def ask(self, who: int, via: int, given: int | str) -> None:
        """Ask those in a closed circle to be let in. Whether there is one by that name isn't said, nor shown by
        anything that happens: asking is one event, whatever it finds."""
        with self.lock:
            text = str(given).strip().removeprefix("#")
            found = [
                str(c.id)
                for c in self.circles.values()
                if (c.id == int(text) if text.isdecimal() else c.name.lower() == text.lower())
                and not (c.pair or c.open or who in c.members or c.whose is not None)
            ]
            self._write("asked", who=who, via=via, paths=found, records=[self.accounts[who]])

    # Words.

    def say(
        self,
        by: int,
        via: int,
        circle: int,
        text: str,
        *,
        answering: int | None = None,
        files: Sequence[str] = (),
        ref: str | None = None,
        at: str | None = None,
        model: str | None = None,
        telling: str | None = None,
    ) -> Message:
        """Say something in a circle `by` sees. Whoever was blind there isn't any more. `telling`, it's something told
        to whoever runs hearth, in a one-to-one with them; what they say answering such a thing answers it."""
        with self.lock:
            if ref is not None and (known := self.refs.get(("message", via, ref))) is not None:
                return self.messages[known]
            text = text.replace("\0", "")
            if not text.strip() and not files:
                msg = "there's nothing to say: give words, files, or both"
                raise Refused(msg, 422)
            self.may_say(by, circle, text, answering)
            if telling is not None:
                host = self._host_for(by, telling)
                if set(self.circles[circle].members) != {by, host.id} or not self.circles[circle].pair:
                    msg = f"what's told to whoever runs hearth is said in your one-to-one with them, @{host.name}"
                    raise Refused(msg, 422)
            who = self.accounts[by]
            id_ = self._new_id()
            kept = self._attach(by, id_, files)
            message = Message(
                id=id_,
                circle=circle,
                by=by,
                via=via,
                name=who.shown,
                at=self._when(at),
                text=text,
                answering=answering,
                model=model or who.model,
                ref=ref,
                files=kept,
                telling=telling,
            )
            records: list[Record] = [message]
            answered = self.messages.get(answering or 0)
            if answered is not None and answered.circle == circle and self._answers(by, answered):
                records.append(replace(answered, answered=message.at))
            found = self.circles[circle]
            if self.blind_in(by, circle) is not None:
                records.append(replace(found, blind={k: v for k, v in found.blind.items() if k != by}))
            self._write("said", who=by, via=via, circle=circle, message=id_, records=records)
            return message

    def may_say(self, by: int, circle: int, text: str, answering: int | None = None) -> None:
        """Refuse what couldn't be said in a circle, with nothing said."""
        if not self.sees(by, circle):
            msg = "there's no such circle you can see"
            raise Refused(msg, 404)
        self._check_words(text)
        self._check_quotes(by, circle, text)
        if answering is not None and not self.sees_message(by, answering):
            msg = f"there's no message {answering} you can read, to answer"
            raise Refused(msg, 404)

    @staticmethod
    def _check_words(text: str) -> None:
        if len(text) > WORDS_AT_MOST:
            msg = f"a message holds {WORDS_AT_MOST:,} characters, and this is {len(text):,}: put it in a file in the circle, and say where"
            raise Refused(msg, 413)

    @staticmethod
    def _when(at: str | None) -> str:
        """When something was said, as whoever carried it says: never later than now."""
        if at is None:
            return now()
        try:
            given = datetime.fromisoformat(at).astimezone()
        except ValueError:
            msg = f"{at} isn't a time as ISO 8601 writes it"
            raise Refused(msg, 422) from None
        return min(given, datetime.now(UTC).astimezone()).isoformat(timespec="seconds")

    def whose(self, message: Message) -> int:
        """Whose say it is what becomes of a message: whoever said it, or, in a conversation brought here, whoever had that."""
        whose = self.circles[message.circle].whose
        return whose if whose is not None and message.had_in is not None else message.by

    def _own(self, by: int, message: int, *, or_carried: bool = False) -> Message:
        """A message of someone's own, where they still see it: or, `or_carried`, to be taken back wherever it is, by
        them or by whoever carried it here."""
        found = self.messages.get(message)
        if found is None or not (or_carried and by in {found.by, found.via, self.whose(found)}):
            found = self.message_for(by, message)
        if by != self.whose(found) and not (or_carried and by in {found.by, found.via}):
            msg = f"message {message} isn't yours"
            raise Refused(msg)
        if found.withdrawn:
            msg = f"message {message} was taken back: say it anew"
            raise Refused(msg, 409)
        return found

    def edit(self, by: int, via: int, message: int, text: str) -> Message:
        with self.lock:
            was = self._own(by, message)
            if was.had_in is not None:
                msg = "that's what was said somewhere else, which stays as it was said there: take it back, rather than change it"
                raise Refused(msg)
            text = text.replace("\0", "")
            self._check_words(text)
            self._check_quotes(by, was.circle, text)
            if text == was.text:
                return was
            # A yes to being quoted was to the words as they were.
            new = replace(was, text=text, edited=now(), may_quote=())
            self._write("edited", who=by, via=via, circle=was.circle, message=message, records=[new])
            return new

    def withdraw(self, by: int, via: int, message: int, why: str = "") -> Message:
        """Take a message back: its words leave every view, and only that it was there stays."""
        with self.lock:
            was = self._own(by, message, or_carried=True)
            new = self._withdrawn(was, why)
            self._write("withdrawn", who=by, via=via, circle=was.circle, message=message, records=[new])
            shutil.rmtree(self.attached / str(message), ignore_errors=True)
            return new

    @staticmethod
    def _withdrawn(was: Message, why: str) -> Message:
        return replace(was, text="", files=(), withdrawn=was.withdrawn or now(), why=" ".join(why.split())[:500])

    def react(self, by: int, via: int, message: int, emoji: str) -> Message:
        with self.lock:
            was = self.message_for(by, message)
            emoji = emoji.strip()[:64]
            if not emoji or was.withdrawn:
                msg = "there's nothing there to react to" if was.withdrawn else "a reaction is an emoji"
                raise Refused(msg, 422)
            if by in was.reactions.get(emoji, ()):
                return was
            new = replace(was, reactions={**was.reactions, emoji: (*was.reactions.get(emoji, ()), by)})
            if self._answers(by, was):
                new = replace(new, answered=now())
            self._write("reacted", who=by, via=via, circle=was.circle, message=message, note=emoji, records=[new])
            return new

    # Files attached to a message.

    def upload(self, by: int, name: str, data: bytes) -> str:
        """Keep a file until the message it comes with is said. Return what to name it by there."""
        plain = "".join(c for c in Path(name).name if c.isprintable()).lstrip(".")[:120] or "file"
        with self.lock:
            id_ = blob_id(f"{by} {now()} {self._new_id()} {plain}".encode() + data[:4096])
            folder = self.uploads / f"{by}-{id_}"
            folder.mkdir(parents=True)
            (folder / plain).write_bytes(data)
            return id_

    def _attach(self, by: int, message: int, uploads: Sequence[str]) -> tuple[Mapping[str, Any], ...]:
        """Put uploaded files with their message."""
        found = []
        for each in uploads:
            here = list(self.uploads.glob(f"{by}-{each}/*")) if re.fullmatch(r"[0-9a-f]{40}", each) else []
            if not here:
                msg = f"no file was uploaded as {each}"
                raise Refused(msg, 422)
            found.append(here[0])
        kept, folder = [], self.attached / str(message)
        for source in found:
            folder.mkdir(parents=True, exist_ok=True)
            to, n = folder / source.name, 1
            while to.exists():
                n += 1
                to = folder / f"{n}-{source.name}"
            kept.append({"name": to.name, "size": source.stat().st_size})
            source.rename(to)
            source.parent.rmdir()
        return tuple(kept)

    def attachment(self, who: int, message: int, name: str) -> Path:
        found = self.message_for(who, message)
        if not any(f["name"] == name for f in found.files):
            msg = f"message {message} has no file {name}"
            raise Refused(msg, 404)
        return self.attached / str(message) / name

    # Someone's exact words, carried somewhere else.

    @staticmethod
    def _quotes_in(message: Message) -> list[re.Match[str]]:
        """The quotes in a message: none in what was said somewhere else, where the same letters meant nothing."""
        return [] if message.had_in is not None else list(QUOTE.finditer(message.text))

    def _may_quote(self, by: int, source: Message, circle: int) -> bool:
        """Whether a message may be quoted in a circle: by whose it is, where it was said, from where anyone could
        read it, or where whose it is agreed. That everyone in a closed circle is in the other too isn't enough:
        others may come, or read it somewhere it's carried to."""
        said_here = self.whose(source) == by or source.circle == circle
        return said_here or circle in source.may_quote or self.circles[source.circle].open

    def _check_quotes(self, by: int, circle: int, text: str) -> None:
        for found in QUOTE.finditer(text):
            source = self.message_for(by, int(found[1]))
            if source.withdrawn:
                msg = f"message {source.id} was taken back, so its words can't be quoted"
                raise Refused(msg, 409)
            passage(source.text, found[2], found[3])
            if not self._may_quote(by, source, circle):
                whose = source.name if source.had_in is None else self.accounts[self.whose(source)].name
                kind = "said in a closed circle" if source.had_in is None else "from a conversation of theirs"
                msg = (
                    f"message {source.id} is {whose}'s, {kind}, so it's quoted in "
                    f"{self.title(circle, by)} only if they agree: `ask_to_quote` asks them. Once they say yes, send this again"
                )
                raise Refused(msg)

    def ask_to_quote(self, by: int, via: int, message: int, circle: int) -> bool:
        """Ask whoever said something whether it may be quoted in a circle. Return whether it already may be."""
        with self.lock:
            source = self.message_for(by, message)
            if not self.sees(by, circle):
                msg = "there's no such circle you can see"
                raise Refused(msg, 404)
            if self._may_quote(by, source, circle):
                return True
            # They're told what it's called as they're asked, and nothing of it after.
            called = self.title(circle, self.whose(source))
            self._write(
                "may_quote",
                who=by,
                via=via,
                circle=circle,
                message=message,
                whom=self.whose(source),
                note=called,
                records=[source],
            )
            return False

    def let_quote(self, by: int, via: int, message: int, circle: int, *, yes: bool) -> Message:
        """Answer whether your words may be quoted in a circle, or take that back."""
        with self.lock:
            was = self._own(by, message)
            asked = [e for e in self.events if e.what == "may_quote" and (e.message, e.circle) == (message, circle)]
            if not asked and not self.sees(by, circle):
                msg = "nobody asked to quote that there"
                raise Refused(msg, 404)
            kept = tuple(c for c in was.may_quote if c != circle)
            new = replace(was, may_quote=(*kept, circle) if yes else kept)
            whom = asked[-1].who if asked else None
            note = "yes" if yes else "no"
            self._write(
                "let_quote", who=by, via=via, circle=circle, message=message, whom=whom, note=note, records=[new]
            )
            return new

    def quotes(self, message: Message, viewer: int | None) -> list[dict[str, Any]]:
        """The words each quote in a message stands for: as `viewer` may read them, or, with none, with `everyone` saying
        whether whoever reads the message may. Withdrawn ones have none."""
        found = []
        for each in self._quotes_in(message):
            source = self.messages.get(int(each[1]))
            told: dict[str, Any] = {"tag": each[0], "message": int(each[1])}
            if source is None or source.withdrawn:
                found.append({**told, "gone": True})
                continue
            everyone = self._may_quote(message.by, source, message.circle)
            blind = viewer is not None and viewer != message.by
            blind = blind and any(self.blind_in(viewer or 0, c) is not None for c in (message.circle, source.circle))
            if viewer is not None and (blind or not everyone) and not self.sees_message(viewer, source.id):
                found.append({**told, "unseen": True})
                continue
            try:
                words = passage(source.text, each[2], each[3])
            except Refused:  # edited since, and those words with it
                found.append({**told, "gone": True})
                continue
            if source.had_in is None:
                words = QUOTE.sub(lambda inner: f"[quoting message {inner[1]}]", words)
            told |= {"from": self.called(source), "at": source.at, "words": words, "everyone": everyone}
            if (came := self.came_from(source)) is not None:
                told["source"] = came
            if viewer is None or self.sees(viewer, source.circle):
                told["circle"] = source.circle
            found.append(told)
        return found

    def called(self, message: Message) -> str:
        """Whose words a message is: the name they showed, with the one they go by where it's another, since anyone may
        show any name."""
        name = self.accounts[message.by].name
        return message.name if message.name.lower() == name.lower() else f"{message.name} (@{name})"

    def came_from(self, message: Message) -> str | None:
        """Where a message was said and what says so, if it's from a conversation brought here: read by hearth, sent as a
        file, or typed up, which is a claim and shows as one wherever it's quoted."""
        if message.had_in is None:
            return None
        via = f"@{self.accounts[message.via].name}"
        how = {
            "shared": "as its share page shows it",
            "sent": f"as the file {via} sent of it says",
            "typed": f"as {via} typed it up, with no record of it",
        }
        return f"said in {message.had_in}, {how[message.record]}"

    def quoted_in(self, message: int) -> list[int]:
        """The messages that quote a message."""
        quoters = sorted(self.quoters.get(message, ()))
        return [m for m in quoters if any(int(q[1]) == message for q in self._quotes_in(self.messages[m]))]

    def quoted_from(self, who: int, circle: int) -> list[int]:
        """The messages of a circle that are quoted somewhere someone reads."""
        return [m for m in self.said_in[circle] if any(self.sees_message(who, q) for q in self.quoted_in(m))]

    def title(self, circle: int, viewer: int) -> str:
        """What a circle is called, to someone: a pair by who else is in it."""
        found = self.circles[circle]
        if not found.pair:
            return found.name
        others = [self.accounts[m].name for m in found.members if m != viewer]
        return f"@{others[0]}" if len(others) == 1 else " and ".join(f"@{o}" for o in others)

    # Conversations had elsewhere.

    def whose_conversation(self, by: int, given: int | None) -> Account:
        """Who had a conversation that `by` brings: `by` themselves, or whoever brought `by` here."""
        me = self.accounts[by]
        bringer = self.accounts.get(me.by) if me.by is not None else None
        if given is None and me.kind == "agent":
            given = bringer.id if bringer is not None and bringer.kind == "person" else None
            if given is None:
                msg = "say `whose` it is: who talked with the agent in it"
                raise Refused(msg, 422)
        found = self.accounts[given if given is not None else by]
        if found.id not in {by, me.by} or found.kind == "app" or found.ended is not None:
            msg = "a conversation is brought by whoever had it, or by an agent they brought here"
            raise Refused(msg)
        return found

    def _agent_in_it(self, by: int, whose: Account, given: int | None) -> Account | None:
        """Who the agent in a conversation is here, as whoever brings it says: them, or someone of theirs."""
        if given is None:
            return None
        found = self.accounts[given]
        if found.id == whose.id or not (found.id == by or found.by in {by, whose.id}):
            msg = f"{found.name} is neither you nor someone you brought here, so what the agent said isn't said to be theirs"
            raise Refused(msg)
        return found

    def _left_there(self, whose: Account, via: int, service: str) -> Account:
        """Who an agent is here that someone talked with elsewhere, where nobody here says they were it: an account that
        nobody is behind."""
        ref = f"conversation: {service}"
        if (known := self.refs.get(("account", whose.id, ref))) is not None:
            return self.accounts[known]
        made = self.bring(whose.id, via, f"{service}-of-{whose.name[:20]}", kind="agent", ref=ref, near=True)
        return self.end(made.id, via)

    def _conversation_here(self, whose: int, conversation: Conversation) -> tuple[Circle | None, list[Turn]]:
        """The circle a conversation was brought to before, if it goes on from there, and what isn't in it yet."""
        for circle in reversed(self.circles.values()):
            if conversation.key is None or circle.conversation != conversation.key or circle.whose != whose:
                continue
            had = [p for m in self.said_in[circle.id] for p in self.messages[m].pieces]
            if whose in circle.members and (new := conversation.after(had)) is not None:
                return circle, new
        return None, conversation.turns

    def would_bring(self, by: int, conversation: Conversation, *, whose: int | None = None) -> dict[str, Any]:
        """What bringing a conversation comes to, with nothing brought."""
        with self.lock:
            circle, new = self._conversation_here(self.whose_conversation(by, whose).id, conversation)
            return self._what_comes(circle, conversation, new)

    @staticmethod
    def _what_comes(circle: Circle | None, conversation: Conversation, new: Sequence[Turn]) -> dict[str, Any]:
        def begins(turn: Turn) -> dict[str, Any]:
            return {"who": "person" if turn.theirs else "agent", "at": turn.at, "text": turn.text[:300]}

        return {
            "circle": circle.id if circle else None,
            "title": circle.name if circle else one_line(conversation.named, 100),
            "had_in": conversation.had_in,
            "messages": len(new),
            "opens": begins(new[0]) if new else None,
            "closes": begins(new[-1]) if new else None,
        }

    def bring_conversation(
        self,
        by: int,
        via: int,
        conversation: Conversation,
        *,
        whose: int | None = None,
        agent: int | None = None,
        bring: Sequence[int] = (),
    ) -> tuple[Circle, dict[str, Any]]:
        """Bring a conversation someone had elsewhere, or what's been said in it since it was: into a closed circle of
        theirs, and of whoever brings it. One commit holds all that's new."""
        with self.lock:
            person = self.whose_conversation(by, whose)
            if bring and by != person.id:
                msg = f"only {person.name} brings others into a conversation of theirs"
                raise Refused(msg)
            circle, new = self._conversation_here(person.id, conversation)
            comes = self._what_comes(circle, conversation, new)
            said_by = self._agent_in_it(by, person, agent)
            if circle is None or new:
                said_by = said_by or self._left_there(person, via, conversation.service)
            at = now()
            if circle is None:
                circle = Circle(
                    id=self._new_id(),
                    name=one_line(conversation.named, 100) or "A conversation",
                    about="",
                    open=False,
                    pair=False,
                    by=by,
                    at=at,
                    members=dict.fromkeys([person.id, by], at),
                    whose=person.id,
                    conversation=conversation.key,
                )
            more = "more " if circle.id in self.circles else ""
            circle = replace(circle, members={**dict.fromkeys([person.id, by], at), **circle.members})
            last, records = at, []
            for turn in new:
                assert said_by is not None
                who = person if turn.theirs else said_by
                last = self._said_at(turn.at) or last
                for n, text in enumerate(in_parts(turn.text.replace("\0", ""), WORDS_AT_MOST)):
                    message = Message(
                        id=self._new_id(),
                        circle=circle.id,
                        by=who.id,
                        via=via,
                        name=who.shown,
                        at=last,
                        text=text,
                        model=one_line(turn.model or "", 80) or None,
                        had_in=conversation.had_in,
                        record=conversation.record,
                        pieces=turn.ids if n == 0 else (),
                    )
                    records.append(message)
            if records or circle != self.circles.get(circle.id):
                many = f"{len(records)} {more}message{'s' if len(records) != 1 else ''}, had in {conversation.had_in}"
                self._write(
                    "conversation",
                    who=by,
                    via=via,
                    circle=circle.id,
                    whom=person.id,
                    note=many,
                    records=[circle, *records],
                )
            for each in bring:
                circle = self.bring_in(by, via, circle.id, each)
            return circle, {**comes, "circle": circle.id, "messages": len(records)}

    def _said_at(self, at: str | None) -> str | None:
        """When something was said, as its own place says, where that's a time."""
        try:
            return self._when(at) if at else None
        except Refused:
            return None

    def take_back_conversation(self, by: int, via: int, circle: int, why: str = "") -> Circle:
        """Take back all that was brought of a conversation: by whose it is, or whoever brought it. What anyone said
        beside it here stays. Brought again, it's brought anew."""
        with self.lock:
            found = self.circles.get(circle)
            if found is None or not self.sees(by, circle):
                msg = "there's no such circle you can see"
                raise Refused(msg, 404)
            if found.whose is None or by not in {found.whose, found.by}:
                msg = "that's taken back by whose conversation it is, or whoever brought it"
                raise Refused(msg)
            here = [self.messages[m] for m in self.said_in[circle]]
            gone = [self._withdrawn(m, why) for m in here if m.had_in is not None and not m.withdrawn]
            new = replace(found, conversation=None)
            if gone or new != found:
                self._write("taken_back", who=by, via=via, circle=circle, records=[new, *gone])
            return new

    # Files.

    def write_files(
        self,
        by: int,
        via: int,
        scope: Scope,
        changes: Mapping[str, Change],
        *,
        note: str = "",
        expect: Mapping[str, str | None] | None = None,
    ) -> Event | None:
        """Change files in a folder. `expect` gives the id each file must have now, or none: where one differs, nothing is written."""
        with self.lock:
            wanted = self.would_change(by, scope, changes, expect=expect)
            if not wanted:
                return None
            here = self.files[scope]
            kind, id_ = scope
            under = f"{kind}s/{id_}/files/"
            event = self._write(
                "files",
                who=by,
                via=via,
                circle=id_ if kind == "circle" else None,
                whom=id_ if kind == "account" else None,
                note=note[:5000],
                paths=sorted(wanted),
                changes={under + p: c for p, c in wanted.items()},
            )
            for path, change in wanted.items():
                if change is None:
                    here.pop(path, None)
                else:
                    here[path] = (change[0], blob_id(change[1]))
            return event

    def would_change(
        self, by: int, scope: Scope, changes: Mapping[str, Change], *, expect: Mapping[str, str | None] | None = None
    ) -> dict[str, Change]:
        """What a change to a folder's files comes to, or a refusal of it, with nothing written."""
        with self.lock:
            if not self.sees_files(by, scope):
                msg = "that folder isn't one you write in"
                raise Refused(msg)
            here = self.files[scope]
            for path, blob in (expect or {}).items():
                if (here[path][1] if path in here else None) != blob:
                    msg = f"`{path}` changed since you last read it: read it again, then change it"
                    raise Refused(msg, 412)
            wanted: dict[str, Change] = {}
            for path, change in changes.items():
                good_path(path)
                if change is None:
                    if path in here:
                        wanted[path] = None
                    continue
                mode, data = change
                if mode not in {PLAIN, PROGRAM}:
                    msg = f"`{path}`: hearth keeps plain files, no links or submodules"
                    raise Refused(msg, 422)
                if len(data) > FILE_AT_MOST:
                    msg = f"`{path}` is past the {FILE_AT_MOST // 2**20} MB hearth keeps in a file"
                    raise Refused(msg, 413)
                if here.get(path) != (mode, blob_id(data)):
                    wanted[path] = change
            after = (set(here) | {p for p, c in wanted.items() if c}) - {p for p, c in wanted.items() if c is None}
            for path in after:
                if any("/".join(path.split("/")[:n]) in after for n in range(1, path.count("/") + 1)):
                    msg = f"`{path}` is under something that's a file"
                    raise Refused(msg, 422)
            return wanted

    # Forgetting.

    def forget(self, message: int) -> None:
        """Rewrite the world's history without what a message said, ever: for when words have to be gone, not only taken
        back. The events stay as they are. Views are made again by whoever keeps them."""
        with self.lock, self.tidying:
            was = self.messages.get(message)
            if was is None or self.tip is None:
                msg = f"there's no message {message}"
                raise Refused(msg, 404)
            blank = self._withdrawn(was, was.why)
            hearth = next(
                iter(self.accounts)
            )  # it's whoever runs hearth who does this, and nobody's words say who else
            self._write("forgot", who=hearth, via=hearth, circle=was.circle, message=message, records=[blank])
            shutil.rmtree(self.attached / str(message), ignore_errors=True)
            versions = dict.fromkeys(self._versions(self._path(was)), self._json(blank)) | self._quoting_less(message)
            fresh = Repo(self.repo.path.with_name("world-new.git"))
            shutil.rmtree(fresh.path, ignore_errors=True)
            fresh.ensure()
            stream = self.repo.git("fast-export", "--show-original-ids", "refs/heads/main")
            fresh.git("fast-import", "--quiet", data=without(stream, versions))
            old = self.repo.path.with_name("world-old.git")
            shutil.rmtree(old, ignore_errors=True)
            self.repo.path.rename(old)
            fresh.path.rename(self.repo.path)
            shutil.rmtree(old)
            heard, self.heard = self.heard, None
            self.load()
            self.heard = heard

    def _versions(self, *paths: str) -> set[str]:
        """Every version these files have had, by its id."""
        raw = self.repo.git("log", "--format=", "--raw", "--no-abbrev", "-z", self.tip or "", "--", *paths)
        return {m.decode() for m in re.findall(rb"\b[0-9a-f]{40}\b", raw)} - {"0" * 40}

    def _quoting_less(self, message: int) -> dict[str, bytes]:
        """Every version of any message that quoted one by its first and last words, without those words."""
        later = [self._path(m) for m in self.messages.values() if m.id > message and m.had_in is None]
        found: dict[str, bytes] = {}
        for blob, data in self.repo.blobs(sorted(self._versions(*later))).items() if later else []:
            kept = json.loads(data)
            text = QUOTE.sub(lambda q: bare(q[1]) if int(q[1]) == message else q[0], kept["text"])
            if text != kept["text"]:
                found[blob] = (json.dumps({**kept, "text": text}, ensure_ascii=False, indent=1) + "\n").encode()
        return found


def in_parts(text: str, at_most: int) -> list[str]:
    """Words too long for one message, in several, each ending where a paragraph does, or a line, or a word, if any does."""
    parts = []
    while len(text) > at_most:
        cut = next((at for mark in ("\n\n", "\n", " ") if (at := text.rfind(mark, 1, at_most)) > 0), at_most)
        parts.append(text[:cut])
        text = text[cut:].lstrip() if cut < at_most else text[cut:]
    return [*parts, text]


def bare(message: int | str) -> str:
    """A quote that names a message, and none of its words."""
    return f'<quote message="{message}"/>'


def without(stream: bytes, versions: Mapping[str, bytes]) -> bytes:
    """What `git fast-export` says of a repository, with each of these versions of a file holding something else instead."""
    out: list[bytes] = []
    at, instead = 0, None
    while at < len(stream):
        end = stream.index(b"\n", at) + 1
        line = stream[at:end]
        at = end
        if line.startswith(b"original-oid "):
            instead = versions.get(line.split()[1].decode())
            continue
        if line.startswith(b"data "):
            size = int(line[5:])
            data, at = stream[at : at + size], at + size
            if instead is not None:
                data = instead
            out += [b"data %d\n" % len(data), data]
            instead = None
            continue
        out.append(line)
    return b"".join(out)


__all__ = ["Account", "Circle", "Event", "Message", "Refused", "World"]
