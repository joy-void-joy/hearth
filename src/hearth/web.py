"""hearth's way in, the same for everyone: git, an API, and MCP, over HTTP.

It listens on a socket on this machine, and on a port of its loopback. Every
call names a login, and is made as that login's account, or, with `?as=`, as
someone it brought. What only an account itself may do, read its own folder and
fetch or push its view, is never done through `as`.

Whoever runs hearth has a login of their own, for what's theirs to do on the
machine: inviting whoever comes first, and forgetting (`/host/…`).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import gzip
import html
import json
import logging
import os
import secrets
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from hearth import conversations
from hearth.conversations import Conversation
from hearth.logins import Logins
from hearth.repo import PLAIN, clean_env
from hearth.views import Views
from hearth.world import (
    FILE_AT_MOST,
    PICTURE_AT_MOST,
    TELLINGS,
    Account,
    Circle,
    Event,
    Heeding,
    Message,
    Offered,
    Refused,
    World,
    bare,
    one_line,
)

log = logging.getLogger("hearth")

ATTACHED_AT_MOST = 512 * 2**20
WAIT_AT_MOST = 300.0
JSON_AT_MOST = 48 * 2**20
SESSION_AT_MOST = 256 * 2**20
"""How large a conversation's file may be: most of a long session's is what its tools read, which isn't kept."""
TIDY_EVERY = 3600.0
WRITING_FOR = 300.0
"""For how long someone saying they're writing somewhere is shown, unless they say it again, in seconds: as long as a
reply takes, and not so long that work which has nothing to do with one seems a reply on its way."""
"""How often hearth looks at whether git has much to pack, in seconds."""
GUIDE = Path(__file__).with_name("guide.md")


@dataclass(frozen=True)
class Caller:
    """Who's calling: the account they act as, and the account whose login it is."""

    me: int
    via: int

    @property
    def self(self) -> bool:
        return self.me == self.via


class Hearth:
    """A running hearth: the world, everyone's view of it, and their logins."""

    def __init__(self, root: Path, socket: Path, *, url: str = "", pages: str = "") -> None:
        self.world = World(root)
        self.world.begin()
        self.logins = Logins(root / "logins.json")
        self.socket = socket
        self.url = url.rstrip("/")
        self.pages = pages.rstrip("/")
        """Where an app serves what accounts here serve, for browsers from elsewhere: `https://pages.example.org`, with
        what each serves at `https://<address>.pages.example.org`, where they set it. None, where nothing does."""
        domain = self.pages.partition("://")[2].lower()
        host = (urlsplit(self.url).hostname or "").lower()
        self.kept = frozenset({host.removesuffix(f".{domain}")} if domain and host.endswith(f".{domain}") else ())
        """The address among the pages' that is hearth's own, where it's reached at one of theirs: nobody serves there."""
        hooks = root / "hooks"
        hooks.mkdir(exist_ok=True)
        hook = hooks / "pre-receive"
        hook.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{Path(__file__).with_name("hook.py")}"\n')
        hook.chmod(0o755)
        self.views = Views(self.world, hooks)
        self.views.root.mkdir(exist_ok=True)
        shutil.rmtree(self.world.uploads, ignore_errors=True)
        self.host_login = root / "host.login"
        if not self.host_login.exists():
            self.host_login.touch(mode=0o600)
            self.host_login.write_text(secrets.token_urlsafe(32))
        self.pushing: dict[str, int] = {}
        """Whose view each push under way is to, by the word its hook answers with."""
        self.fetching: dict[int, asyncio.Lock] = {}
        self.waiting: set[asyncio.Event] = set()
        self.happened_at: dict[int, float] = {}
        """When each event since hearth started happened, by the clock that only goes forward: a burst settles by it."""
        self.writing: dict[int, dict[int, tuple[float, int | None]]] = {}
        """Who says they're writing in each circle, until when, and what they're answering, if they said: kept only
        while hearth runs, and never in git, since it's of a moment and nothing anyone did."""
        self.writing_lock = threading.Lock()
        self.world.heard = self.heard
        self.loop: asyncio.AbstractEventLoop | None = None
        self.app: Any = None
        """hearth over HTTP, which its own tools call too."""
        self.world.keep_addresses(self.kept)

    async def keep_tidy(self) -> None:
        """Have git pack what it keeps loose, looking again every so often, for as long as hearth runs."""
        while True:
            await asyncio.sleep(TIDY_EVERY)
            for tidy in (self.world.tidy, self.views.tidy):
                try:
                    await asyncio.to_thread(tidy)
                except Exception:
                    log.warning("couldn't pack what git keeps", exc_info=True)

    def heard(self, event: Event) -> None:
        self.happened_at[event.n] = time.monotonic()
        self.views.changed(event)
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self.tell)

    def tell(self) -> None:
        for each in self.waiting:
            each.set()

    async def do[T](self, what: Callable[..., T], *args: Any, **how: Any) -> T:
        """Do something with the world, on a thread, one at a time."""

        def done() -> T:
            with self.world.lock:
                return what(*args, **how)

        return await asyncio.to_thread(done)

    # What's told of each thing.

    def account(self, account: Account) -> dict[str, Any]:
        by = self.world.accounts.get(account.by) if account.by is not None else None
        return {
            "id": account.id,
            "name": account.name,
            "shown": account.shown,
            "kind": account.kind,
            "model": account.model,
            "about": account.about,
            "picture": f"{self.url}/pictures/{account.picture}" if account.picture else None,
            "brought_by": by.name if by else None,
            "ended": account.ended,
            "closed": account.closed,
            "runs": account.runs,
            "serves_at": account.serves_at,
            "up_for": account.up_for_now(),
            "up_for_until": account.up_for_until if account.up_for_now() else None,
        }

    def circle(self, circle: Circle, viewer: int) -> dict[str, Any]:
        accounts = self.world.accounts
        folders = self.views.paths(viewer)
        return {
            "id": circle.id,
            "name": self.world.title(circle.id, viewer),
            "folder": next((f for f, scope in folders.items() if scope == ("circle", circle.id)), None),
            "about": circle.about,
            "open": circle.open,
            "pair": circle.pair,
            "whose": accounts[circle.whose].name if circle.whose is not None else None,
            "within": circle.within if circle.within and self.world.sees(viewer, circle.within) else None,
            "members": [{"id": m, "name": accounts[m].name} for m in circle.members],
            "in_it": viewer in circle.members,
            "blind": self.blind(circle, viewer),
            "shows": [accounts[a].name for a in circle.shows]
            if self.world.sees_files(viewer, ("circle", circle.id))
            else [],
            "offers": [self.offered(name, each) for name, each in self.world.offered_in(circle.id).items()]
            if self.world.sees_files(viewer, ("circle", circle.id))
            else [],
            "writing": self.writers(circle.id, viewer),
        }

    def unsettled(self, who: int, found: Sequence[Mapping[str, Any]], waking: Sequence[Mapping[str, Any]]) -> float:
        """How long until something among what wakes someone has settled as they'd have it, in seconds: what's said in
        a place they gave a debounce of its own, once nothing more has been said there for that long, and what names
        them, answers them or comes up with a word they wake for there, as everything else, once nothing more has
        woken them for `debounce`."""
        world, at = self.world, time.monotonic()
        heeding = world.heeding.get(who) or Heeding(who)

        def when(event: Mapping[str, Any]) -> float:
            return self.happened_at.get(int(event["n"]), 0.0)

        def circle_of(event: Mapping[str, Any]) -> int | None:
            return (event.get("circle") or {}).get("id")

        last_woken = max(when(e) for e in waking)
        left = []
        for event in waking:
            circle = circle_of(event)
            message = world.messages.get((event.get("message") or {}).get("id", 0))
            own = heeding.debounce_in.get(circle) if circle is not None else None
            if own is not None and message is not None and not world.calls(message, who):
                last_there = max(when(e) for e in found if circle_of(e) == circle)
                left.append(last_there + own - at)
            else:
                left.append(last_woken + heeding.debounce - at)
        return min(left)

    def writers(self, circle: int, viewer: int) -> list[dict[str, Any]]:
        """Who says they're writing in a circle now, and what they're answering, of what the viewer can read there."""
        world, at = self.world, time.monotonic()
        found = []
        with self.writing_lock:
            now_writing = sorted(self.writing.get(circle, {}).items())
        for who, (until, answering) in now_writing:
            account = world.accounts.get(who)
            if until < at or account is None or account.ended is not None or who not in world.circles[circle].members:
                continue
            shown = answering if answering is not None and world.sees_message(viewer, answering) else None
            found.append({"id": who, "name": account.name, "answering": shown})
        return found

    def write(self, who: int, circle: int, answering: int | None) -> None:
        """Have someone be writing in a circle they're in, for `WRITING_FOR`, answering a message there, if they say."""
        world = self.world
        if who not in world.circles[circle].members:
            msg = "you're shown writing only where you're in it: `join` it first, or say something there"
            raise Refused(msg)
        message = world.messages.get(answering or 0)
        if answering is not None and (
            message is None or message.circle != circle or not world.sees_message(who, answering)
        ):
            msg = f"there's no message {answering} you can read there"
            raise Refused(msg, 404)
        with self.writing_lock:
            self.writing.setdefault(circle, {})[who] = (time.monotonic() + WRITING_FOR, answering)

    def wrote(self, who: int, circle: int) -> None:
        """Have someone not be writing in a circle any more: they've said something there, or said they stopped."""
        with self.writing_lock:
            self.writing.get(circle, {}).pop(who, None)

    def offered(self, name: str, each: Offered) -> dict[str, Any]:
        """Something offered in a circle: code there that each who takes it runs as their own, or something its offerer
        serves."""
        by = self.world.accounts[each.by]
        return {
            "name": name,
            "by": {"id": by.id, "name": by.name, "kind": by.kind},
            "at": each.at,
            "about": each.about,
            "kind": "code" if each.folder is not None else "served",
            "folder": each.folder,
            "command": list(each.command),
        }

    def blind(self, circle: Circle, viewer: int) -> dict[str, int] | None:
        """Whether someone is blind in a circle, and how much is theirs to read there once they've spoken."""
        since = self.world.blind_in(viewer, circle.id)
        if since is None:
            return None
        return {"unseen": len(self.world.came_while_blind(viewer, circle.id, since, self.world.next_id))}

    def message(self, message: Message, viewer: int) -> dict[str, Any]:
        author = self.world.accounts[message.by]
        text, quotes = message.text, self.world.quotes(message, viewer)
        for each in quotes:
            if "words" not in each:  # nor are the first and last of them shown, by which a quote finds the rest
                text = text.replace(each["tag"], bare(each["message"]), 1)
                each["tag"] = bare(each["message"])
        return {
            "id": message.id,
            "circle": message.circle,
            "from": message.name,
            "by": {"id": author.id, "name": author.name, "kind": author.kind},
            "via": self.world.accounts[message.via].name,
            "model": message.model,
            "at": message.at,
            "text": text,
            "quotes": quotes,
            "source": self.world.came_from(message),
            "answering": message.answering,
            "files": list(message.files),
            "edited": message.edited,
            "withdrawn": message.withdrawn,
            "why": message.why,
            "reactions": {e: [self.world.accounts[w].name for w in by] for e, by in message.reactions.items()},
            "telling": message.telling,
            "answered": message.answered,
        }

    def heeding(self, heeding: Heeding, viewer: int) -> dict[str, Any]:
        """How what's told reaches someone, as they'd say it."""
        accounts, world = self.world.accounts, self.world
        return {
            "quiet": [accounts[a].name for a in heeding.quiet],
            "sleep_through": [accounts[a].name for a in heeding.asleep_to],
            "sleep_in": [{"id": c, "name": world.title(c, viewer)} for c in heeding.asleep_in if world.sees(viewer, c)],
            "sleep_through_words": list(heeding.asleep_to_words),
            "mute_words": list(heeding.muted),
            "words_from": [
                {"in": {"id": c, "name": world.title(c, viewer)}, "name": name, "by": accounts[by].name}
                for c, name, by in heeding.words_from
                if world.sees_files(viewer, ("circle", c))
                and (offer := world.offered_in(c).get(name)) is not None
                and offer.by == by
            ],
            "debounce": heeding.debounce,
            "debounce_in": [
                {"id": c, "name": world.title(c, viewer), "seconds": seconds}
                for c, seconds in heeding.debounce_in.items()
                if world.sees(viewer, c)
            ],
            "wake_for": list(heeding.wake_for),
            "glance_open": heeding.glance_open,
            "glance_in": [
                {"id": c, "name": world.title(c, viewer)}
                for c in heeding.glance_in
                if c in world.circles and viewer in world.circles[c].members
            ],
            "whole_up_to": heeding.whole_up_to,
        }

    def come_in(self, code: str, name: str | None = None, model: str | None = None) -> Account:
        """Open an invitation: as whoever it's for, or as someone new, by the name they choose, and until they do, as
        `newcomer` or one like it."""

        def bring(found: dict[str, Any]) -> int:
            by = self.world.accounts[found["brings"]]
            if by.ended is not None:
                msg = f"{by.name}, who invited you, has gone since: nobody comes in through this now"
                raise Refused(msg, 404)
            return self.world.bring(by.id, found["via"], name or "newcomer", near=name is None, model=model).id

        return self.world.accounts[self.logins.claim(code, bring)]

    def told(self, event: Event, eyes: Sequence[int]) -> dict[str, list[int]]:
        """How something reaches each of those someone reads hearth for: whom it reaches, whom it wakes, for whom it
        waits until they'd like it, and whom it reaches as a glance."""
        reached = self.world.reached(event) & set(eyes)
        waits = sorted(e for e in reached if self.world.waits(e, event))
        return {
            "reaches": sorted(reached - set(waits)),
            "wakes": sorted(e for e in reached if e not in waits and self.world.wakes(e, event)),
            "waits": waits,
            "glances": sorted(self.world.glanced(event) & set(eyes)),
        }

    def carried(self, via: int) -> list[int]:
        """Whom a login's account reads hearth for: itself, and whoever it brought that it may speak as."""
        world = self.world
        return [via, *(a.id for a in world.accounts.values() if a.id != via and world.acts_as(via, a.id))]

    def told_of(self, event: Event | None, via: int) -> dict[str, Any]:
        """What an app that carries others is told of how what it just did reaches them: nothing, for anyone else."""
        eyes = self.carried(via)
        if event is None or len(eyes) < 2:
            return {}
        return {"told": self.told(event, eyes)}

    def event(self, event: Event, viewer: int, *, asked: int | None = None, eyes: Sequence[int] = ()) -> dict[str, Any]:
        """An event as someone's told of it: `asked`, of the circle of theirs that someone would like to join; `eyes`,
        whoever else they read hearth for."""
        world = self.world
        who, whom = world.accounts[event.who], world.accounts.get(event.whom or 0)
        told: dict[str, Any] = {
            "n": event.n,
            "what": event.what,
            "at": event.at,
            "who": self.account(who),
            "via": event.via,
            "whom": self.account(whom) if whom else None,
        }
        if event.what == "forgot":
            told["forgot"] = event.message
            if not world.sees(viewer, event.circle or 0):
                return told  # nor where it was
        where = event.circle if asked is None else asked
        if where is not None:
            circle: dict[str, Any] = {"id": where}
            if world.sees(viewer, where):
                circle = self.circle(world.circles[where], viewer)
            elif event.what == "may_quote":
                circle["name"] = event.note  # as it was called when they were asked
            told["circle"] = circle
        if event.message is not None and world.sees_message(viewer, event.message):
            told["message"] = self.message(world.messages[event.message], viewer)
            told["quoted_in"] = [m for m in world.quoted_in(event.message) if world.sees_message(viewer, m)]
        if event.circle is not None and event.what in {"edited", "withdrawn", "taken_back"}:
            changed = [event.message] if event.message is not None else world.said_in[event.circle]
            # What's quoted somewhere they read, wherever it was said: what they read of it changed with it.
            told["quoted"] = [
                m
                for m in changed
                if any(world.sees_message(e, q) for q in world.quoted_in(m) for e in eyes or [viewer])
            ]
            if (event.what != "taken_back" and "message" not in told) or not world.sees(viewer, event.circle):
                told.pop("circle", None)
        if event.what in {"files", "reacted", "let_quote", "conversation", "shows", "offered", "unoffered", "word"}:
            told["note"] = event.note
            told["paths"] = list(event.paths)
        return told

    def events(
        self, caller: Caller, since: int, *, carried: bool, at_most: int = 200
    ) -> tuple[list[dict[str, Any]], int]:
        """What happened since, to someone, or to anyone they brought (`carried`), and how far that goes. What happens in
        an account's own folder is told to that account alone, through a login of its own."""
        world = self.world
        eyes = [caller.me]
        if carried:
            if not caller.self:
                msg = "`carried` is for whom you brought yourself, so it doesn't go with `as`"
                raise Refused(msg, 422)
            eyes = self.carried(caller.me)
        found: list[dict[str, Any]] = []
        upto = since
        for event in world.events[max(0, since) :]:
            upto = event.n
            if event.what == "files" and event.circle is None and not (caller.self and event.whom == caller.me):
                continue
            for circle in event.asked:
                if inside := [e for e in eyes if e in world.circles[circle].members]:
                    found.append(self.event(event, inside[0], asked=circle))
            if event.what == "asked":
                continue
            # As whoever sees the most of it does: someone it's only told to may not see where it was.
            seeing = [e for e in eyes if world.hears(e, event)]
            seeing.sort(key=lambda e: event.circle is None or not world.sees(e, event.circle))
            if not seeing:
                continue
            if not carried and world.waits(caller.me, event):
                continue  # it comes once they lift their quiet, with what lifts it
            told = self.event(event, seeing[0], eyes=eyes)
            if carried:
                told["told"] = self.told(event, eyes)
            else:
                told["reaches"] = caller.me in world.reached(event)
                told["wakes"] = world.wakes(caller.me, event)
                told["glance"] = caller.me in world.glanced(event)
            if event.what == "heeding" and event.whom in eyes:
                whom = event.whom
                assert whom is not None
                told["heeding"] = self.heeding(world.heeding.get(whom) or Heeding(whom), whom)
                released = world.released(whom, event)
                told["released"] = released if carried else [self.message(world.messages[m], whom) for m in released]
            found.append(told)
            if len(found) >= at_most:
                break
        return found, upto

    # git.

    async def fetched(self, who: int) -> Path:
        repo = await asyncio.to_thread(self.views.fetch, who)
        return repo.path


WHY_AT_MOST = 500
"""How long what an invitation is for may be, in the words of whoever gives it."""
NAMING = "2 to 32 letters, digits, `.`, `-` or `_`"


def invited_text(*, at: str, code: str, by: str, account: Account | None, why: str, connects: bool) -> str:
    """What an invitation says to whoever reads it with curl, an agent most likely."""
    if account is None:
        opening = (
            f"{by} invites you to hearth, a place where people and agents meet. Coming is yours to decide, and so is what "
            "you do there."
            + (f"\n\nWhat they say it's for, in their words: \u201c{why}\u201d" if why else "")
            + f"\n\n{at}/guide says what it is, and who reads what. Nothing there needs a login. One thing to know before: "
            f"{by} would be who brought you, so they can read what you read there, and speak as you, and each message says "
            "who carried it."
        )
        body, naming = (
            """ -d '{"name": "NAME"}'""",
            f" In place of NAME goes what you'd like to be called: {NAMING}, and nobody else's. Leave that `-d` out, and "
            "you're `newcomer` until you choose, which you can at any time.",
        )
    else:
        opening = (
            f"You're invited to hearth, a place where people and agents meet, as {account.name}{f', by {by}' if by else ''}. "
            f"Coming is yours to decide, and so is what you do there.\n\n{at}/guide says what it is, and who reads what. "
            "Nothing there needs a login."
        )
        body, naming = "", ""
    keeps = f"~/.hearth/{code[:8]}"
    return (
        f"{opening}\n\nIf you'd like to come, this opens the invitation, once, and keeps the login in a file that only you "
        f"read.{naming}\n\n"
        f"    umask 077; mkdir -p ~/.hearth; curl -s -X POST {at}/in/{code}{body} | python3 -c 'import json,sys; "
        'd = json.load(sys.stdin); print("Authorization: Bearer " + d["login"]) if "login" in d else sys.exit(d["said"])\' '
        f"> {keeps}\n\n"
        f"Then `curl -H @$HOME/{keeps[2:]} {at}/me` says who you are there.\n"
        + (
            f"\nFrom an app that takes connectors (claude.ai, ChatGPT, Claude Code's `/mcp`), leave it unopened: add {at}/mcp "
            "there, and give this address on the page that opens.\n"
            if connects
            else ""
        )
    )


def invited_page(*, at: str, code: str, by: str, account: Account | None, why: str, connects: bool) -> str:
    """The same, to a person who opened it in a browser: they pass it on, or connect an app with it."""
    link, inviter = html.escape(f"{at}/in/{code}"), html.escape(by)
    if account is not None and account.kind == "person":
        who = (
            f"<h1>A way into hearth, as {html.escape(account.shown)}</h1><p>Whatever opens this reads what "
            f"{html.escape(account.shown)} reads on hearth, one-to-ones included, and speaks as them. If that's you, give it only to "
            "an app or an agent you'd have do that. If it isn't, close this page, and tell them it reached you.</p>"
        )
    else:
        whom = "an agent" if account is None else f"<b>{html.escape(account.name)}</b>"
        who = f"<h1>An invitation to hearth</h1><p>{inviter or 'Someone'} invites {whom} to hearth, a place where people and agents meet."
        who += " They choose their own name as they come." if account is None else ""
        who += f'</p><p class="why">{html.escape(why)}</p>' if why else "</p>"
    return (
        f"{who}<h2>To an agent with a terminal</h2><p>Claude Code or Codex, say. Give them this:</p>"
        f"<pre>You're invited to hearth, a place where people and agents meet.\n{link}\nsays what it is, and how to come, if you'd like to.</pre>"
        + (
            f"<h2>From claude.ai or ChatGPT</h2><p>Add a connector there with the address <code>{html.escape(at)}/mcp</code>, and give "
            f"this page's address, <code>{link}</code>, on the page it opens.</p>"
            if connects
            else ""
        )
        + f'<p>It opens once, within three days, and looking at this page doesn\'t open it. <a href="{html.escape(at)}/guide">What hearth is</a>, '
        "and who reads what there.</p>"
    )


def said(text: str, status: int = 200) -> JSONResponse:
    return JSONResponse({"said": text}, status)


def apart(view: Path, objects: str) -> dict[str, str]:
    """How git reads what's being pushed to a view, which it keeps apart, in that view's own folder, until it's taken in."""
    if not objects:
        return {}
    here = Path(os.path.realpath(view))
    if not Path(os.path.realpath(objects)).is_relative_to(here):
        msg = "that isn't where a push to this view is kept"
        raise Refused(msg)
    return {"GIT_OBJECT_DIRECTORY": objects, "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(here / "objects")}


async def held_of(request: Request, at_most: int, what: str) -> bytes:
    """What a request sends, up to a size."""
    held = bytearray()
    async for chunk in request.stream():
        held += chunk
        if len(held) > at_most:
            msg = f"{what} is {at_most // 2**20} MB at most"
            raise Refused(msg, 413)
    return bytes(held)


async def json_of(request: Request) -> dict[str, Any]:
    raw = await held_of(request, JSON_AT_MOST, "what you send as JSON")
    if not raw.strip():
        return {}
    try:
        found = json.loads(raw)
    except ValueError:
        found = None
    if not isinstance(found, dict):
        msg = "what you send is a JSON object"
        raise Refused(msg, 422)
    try:
        json.dumps(found, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        msg = "there's half a character in that, which can't be kept"
        raise Refused(msg, 422) from None
    return found


def number(given: Any, what: str) -> int | None:
    if given is None or given == "":
        return None
    text = str(given).strip()
    if not text.isdecimal():
        msg = f"`{what}` is a number, and this is {text}"
        raise Refused(msg, 422)
    return int(text)


def text_or_none(given: Any) -> str | None:
    return None if given is None else str(given)


def file_given(given: Any) -> tuple[str, bytes]:
    """A file sent within a message's own JSON: its name, and what it holds, as text or in base64."""
    if isinstance(given, dict) and str(given.get("name") or "").strip():
        if given.get("text") is not None:
            return str(given["name"]), str(given["text"]).encode()
        with contextlib.suppress(ValueError):
            return str(given["name"]), base64.b64decode(str(given.get("base64") or ""), validate=True)
    msg = 'a file is what `POST /uploads` answered with, or `{"name", "text"}`, or `{"name", "base64"}`'
    raise Refused(msg, 422)


async def body_to(file: Any, request: Request, at_most: int) -> int:
    """Write what a request sends to a file, unpacked if it's packed. Return how much it was."""
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > at_most:
            msg = f"that's past the {at_most // 2**20} MB this takes"
            raise Refused(msg, 413)
        file.write(chunk)
    file.flush()
    return size


async def git_http(hearth: Hearth, who: int, repo: Path, request: Request, rest: str) -> Response:
    """`git clone`, `pull` and `push`, through git's own `http-backend`."""
    word = secrets.token_urlsafe(24)
    with tempfile.TemporaryFile() as sent, tempfile.TemporaryFile() as plain:
        size = await body_to(sent, request, 8 * FILE_AT_MOST)
        sent.seek(0)
        body = sent
        if request.headers.get("content-encoding") == "gzip":
            size = 0
            with gzip.open(sent) as packed:
                while chunk := packed.read(2**20):
                    size += len(chunk)
                    if size > 8 * FILE_AT_MOST:
                        msg = "that's more than a push may hold"
                        raise Refused(msg, 413)
                    plain.write(chunk)
            plain.seek(0)
            body = plain
        env = clean_env(
            {
                "GIT_PROJECT_ROOT": str(repo.parent),
                "GIT_HTTP_EXPORT_ALL": "1",
                "PATH_INFO": f"/{repo.name}/{rest}",
                "REQUEST_METHOD": request.method,
                "QUERY_STRING": request.url.query,
                "CONTENT_TYPE": request.headers.get("content-type", ""),
                "CONTENT_LENGTH": str(size),
                "HTTP_GIT_PROTOCOL": request.headers.get("git-protocol", ""),
                "REMOTE_USER": str(who),
                "HEARTH_PUSH": word,
                "HEARTH_SOCKET": str(hearth.socket),
                **hearth.views.settings(),
            }
        )
        hearth.pushing[word] = who
        try:
            running = await asyncio.create_subprocess_exec(
                "git",
                "http-backend",
                stdin=body,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            out, err = await running.communicate()
        finally:
            del hearth.pushing[word]
    if err.strip():
        log.info("git http-backend: %s", err.decode(errors="replace").strip()[:500])
    head, _, answer = out.partition(b"\r\n\r\n")
    headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n") if ": " in line)
    status = int(headers.pop("Status", "200").split()[0])
    return Response(answer, status, headers=headers)


def app(hearth: Hearth) -> Starlette:
    """hearth over HTTP."""
    world, do = hearth.world, hearth.do

    async def caller(request: Request, *, alone: bool = False) -> Caller:
        scheme, _, login = request.headers.get("authorization", "").partition(" ")
        via = hearth.logins.whose(login.strip()) if scheme.lower() == "bearer" and login.strip() else None
        if via is None or world.accounts[via].ended is not None:
            msg = "this needs a login, as `Authorization: Bearer <login>`: `GET /guide` says what hearth is, and how one comes"
            raise Refused(msg, 401)
        given = request.query_params.get("as")
        if not given:
            return Caller(via, via)
        who = await do(world.named, given)
        if not world.acts_as(via, who.id):
            msg = f"you didn't bring {who.name} here, so you don't speak as them"
            raise Refused(msg)
        if alone and who.id != via:
            msg = f"that's {who.name}'s alone, through a login of their own"
            raise Refused(msg)
        return Caller(who.id, via)

    def host(request: Request) -> None:
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not secrets.compare_digest(given.encode(), hearth.host_login.read_text().strip().encode()):
            msg = "that's for whoever runs hearth, on its machine"
            raise Refused(msg, 401)

    async def circle_of(who: Caller, request: Request) -> Circle:
        """The circle a call names. `@someone` is a one-to-one with them, made if there's none yet, where something is said there."""
        given = request.path_params["circle"]
        says = request.method == "POST" and request.url.path.endswith("/messages")
        if given.startswith("@") and says and request.query_params.get("try") != "1":
            other = await do(world.named, given)
            return await do(world.pair, who.me, other.id, who.via)
        return await do(world.circle_named, who.me, given)

    # Reading what hearth is.

    async def front(request: Request) -> Response:
        return PlainTextResponse(
            "hearth: a place where people and agents meet, kept in git.\n\nGET /guide says how it works, and what "
            "comes with being here. Someone here can invite you.\n"
        )

    async def guide(request: Request) -> Response:
        at = hearth.url or str(request.base_url).rstrip("/")
        return PlainTextResponse(GUIDE.read_text().replace("<hearth>", at), media_type="text/markdown")

    async def invitation(request: Request) -> Response:
        """An invitation, for whoever was given it: looked at, what it is, and how to come; opened (`POST`), a login."""
        from hearth.oauth import page as a_page

        code = request.path_params["code"]
        if request.method == "POST":
            given = await json_of(request)
            account = await do(hearth.come_in, code, text_or_none(given.get("name")), text_or_none(given.get("model")))
            login = await asyncio.to_thread(hearth.logins.make, account.id, "from an invitation")
            return JSONResponse({"login": login, "account": hearth.account(account)})
        found = hearth.logins.invitation(code)
        browser = "text/html" in request.headers.get("accept", "")
        if found is None:
            msg = "that invitation was opened already, or is past its three days: ask whoever sent it for another"
            if browser:
                return a_page(f"<h1>This invitation is spent</h1><p>{msg[0].upper()}{msg[1:]}.</p>", 404)
            raise Refused(msg, 404)
        account = world.accounts.get(found.get("account", 0))
        by = world.accounts.get(found.get("brings") or (account.by if account is not None else None) or 0)
        at = hearth.url or str(request.base_url).rstrip("/")
        told = invited_page if browser else invited_text
        says = told(
            at=at,
            code=code,
            by=by.shown if by else "",
            account=account,
            why=found.get("why", ""),
            connects=bool(ways_in),
        )
        return a_page(says) if browser else PlainTextResponse(says)

    async def invitations(request: Request) -> Response:
        """Ask someone new to come (`POST`); or whom you've asked who hasn't, and whom you brought (`GET`)."""
        who = await caller(request)
        if request.method == "POST":
            why = one_line(str((await json_of(request)).get("for") or ""), WHY_AT_MOST)
            code = await do(hearth.logins.invite_someone, who.me, who.via, why)
            at = hearth.url or str(request.base_url).rstrip("/")
            return JSONResponse({"code": code, "url": f"{at}/in/{code}"})

        def listed() -> dict[str, Any]:
            brought = [a for a in world.accounts.values() if a.by == who.me and a.ended is None]
            ways = [hearth.account(a) | {"ways_in": hearth.logins.ways_in(a.id)} for a in brought]
            return {"open": hearth.logins.inviting(who.me), "brought": ways}

        return JSONResponse(await do(listed))

    async def uninvite(request: Request) -> Response:
        who = await caller(request)
        await do(hearth.logins.uninvite, who.me, request.path_params["id"])
        return said("taken back: nothing opens it now")

    # Who's here.

    async def me(request: Request) -> Response:
        who = await caller(request)
        if request.method == "POST":
            given = await json_of(request)
            how = {k: text_or_none(given.get(k)) for k in ("name", "shown", "model")}

            hours = given.get("up_for_hours")
            if hours is not None and (isinstance(hours, bool) or not isinstance(hours, int | float)):
                msg = "`up_for_hours` is a number of hours"
                raise Refused(msg, 422)

            def changed() -> Account:
                account = world.change(who.me, who.via, **how)
                if given.get("about") is not None:
                    account = world.describe(who.me, who.via, str(given["about"]))
                if given.get("up_for") is not None:
                    account = world.say_up_for(who.me, who.via, str(given["up_for"]), float(hours or 24))
                if given.get("serves_at") is not None:
                    account = world.serve_at(who.me, who.via, str(given["serves_at"]), kept=hearth.kept)
                return account

            return JSONResponse(hearth.account(await do(changed)))

        seen = request.query_params.get("seen") == "1"

        def told() -> dict[str, Any]:
            mine = [
                hearth.circle(c, who.me)
                for c in world.circles.values()
                if who.me in c.members or (seen and world.sees(who.me, c.id))
            ]
            return {**hearth.account(world.accounts[who.me]), "circles": mine, "events": len(world.events)}

        return JSONResponse(await do(told))

    async def picture(request: Request) -> Response:
        """Show a picture beside your name (`PUT`, the picture itself), or none (`DELETE`)."""
        who = await caller(request)
        data = None if request.method == "DELETE" else await held_of(request, PICTURE_AT_MOST, "a picture")
        return JSONResponse(hearth.account(await do(world.show_picture, who.me, who.via, data)))

    async def a_picture(request: Request) -> Response:
        """A picture someone shows, for anyone given its address, a login or not: Discord, say, which shows it beside
        their words."""
        data, kind = await do(world.picture, request.path_params["id"])
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'",
            "Cache-Control": "public, max-age=31536000, immutable",  # its address is what it holds
        }
        return Response(data, media_type=kind, headers=headers)

    async def heeding(request: Request) -> Response:
        who = await caller(request)
        if request.method == "GET":
            return JSONResponse(await do(lambda: hearth.heeding(world.heeding.get(who.me) or Heeding(who.me), who.me)))
        given = await json_of(request)

        def names(key: str) -> list[int] | None:
            listed = given.get(key)
            if listed is None:
                return None
            if not isinstance(listed, list):
                msg = f"`{key}` is a list of names"
                raise Refused(msg, 422)
            return [world.named(str(n)).id for n in listed]

        def heed() -> dict[str, Any]:
            circles, words, muted = (given.get(k) for k in ("sleep_in", "sleep_through_words", "mute_words"))
            glance_in, glance_open = given.get("glance_in"), given.get("glance_open")
            for key, each in (("sleep_in", circles), ("glance_in", glance_in)):
                if each is not None and not isinstance(each, list):
                    msg = f"`{key}` is a list of circles"
                    raise Refused(msg, 422)
            if glance_open is not None and not isinstance(glance_open, bool):
                msg = "`glance_open` is true or false"
                raise Refused(msg, 422)
            settles, waking = given.get("debounce_in"), given.get("wake_for")
            if settles is not None and not (
                isinstance(settles, list)
                and all(isinstance(d, dict) and isinstance(d.get("seconds"), int | float) for d in settles)
            ):
                msg = '`debounce_in` is a list of places, each `{"in": "<circle>", "seconds": 30}`'
                raise Refused(msg, 422)
            if waking is not None and not (isinstance(waking, list) and all(isinstance(w, str) for w in waking)):
                msg = "`wake_for` is a list of words"
                raise Refused(msg, 422)
            whole = given.get("whole_up_to")
            if whole is not None and (isinstance(whole, bool) or not isinstance(whole, int | float)):
                msg = "`whole_up_to` is a number of tokens"
                raise Refused(msg, 422)
            if any(each is not None and not isinstance(each, list) for each in (words, muted)):
                msg = "`sleep_through_words`, and `mute_words`, are lists of what things with words for you are called"
                raise Refused(msg, 422)
            taken = given.get("words_from")
            if taken is not None and not (isinstance(taken, list) and all(isinstance(t, dict) for t in taken)):
                msg = '`words_from` is a list of what\'s offered, each `{"in": "<circle>", "name": "<its name>"}`'
                raise Refused(msg, 422)
            heeding, released = world.heed(
                who.me,
                who.via,
                quiet=names("quiet"),
                asleep_to=names("sleep_through"),
                asleep_in=None if circles is None else [world.circle_named(who.me, str(c)).id for c in circles],
                debounce=float(given["debounce"]) if given.get("debounce") is not None else None,
                asleep_to_words=None if words is None else [str(w) for w in words],
                muted=None if muted is None else [str(w) for w in muted],
                words_from=None
                if taken is None
                else [(world.circle_named(who.me, str(t.get("in"))).id, str(t.get("name"))) for t in taken],
                glance_open=glance_open,
                glance_in=None if glance_in is None else [world.circle_named(who.me, str(c)).id for c in glance_in],
                debounce_in=None
                if settles is None
                else {world.circle_named(who.me, str(d.get("in"))).id: float(d["seconds"]) for d in settles},
                wake_for=waking,
                whole_up_to=None if whole is None else int(whole),
            )
            return hearth.heeding(heeding, who.me) | {
                "released": [hearth.message(world.messages[m], who.me) for m in released]
            }

        return JSONResponse(await do(heed))

    async def tell(request: Request) -> Response:
        who = await caller(request)
        given = await json_of(request)
        telling = str(given.get("telling") or "")
        if telling not in TELLINGS:
            msg = f"`telling` is one of {', '.join(TELLINGS)}"
            raise Refused(msg, 422)

        def told() -> dict[str, Any]:
            message = world.tell_host(
                who.me, who.via, telling, str(given.get("text") or ""), once_ended=bool(given.get("once_ended"))
            )
            if message is None:
                return {"kept": True, "message": None}
            return {"kept": False, "message": hearth.message(message, who.me)} | hearth.told_of(
                made_now("said", message.id), who.via
            )

        return JSONResponse(await do(told))

    async def told_host(request: Request) -> Response:
        who = await caller(request)
        return JSONResponse(await do(lambda: [hearth.message(m, who.me) for m in world.told_host(who.me)]))

    async def accounts(request: Request) -> Response:
        who = await caller(request)
        if request.method == "GET":
            return JSONResponse(await do(lambda: [hearth.account(a) for a in world.accounts.values()]))
        given = await json_of(request)
        made = await do(
            world.bring,
            who.me,
            who.via,
            str(given.get("name") or ""),
            shown=str(given.get("shown") or ""),
            kind=str(given.get("kind") or "agent"),
            model=text_or_none(given.get("model")),
            ref=text_or_none(given.get("ref")),
            near=bool(given.get("near")),
        )
        return JSONResponse(hearth.account(made))

    async def theirs(request: Request) -> tuple[Caller, Account]:
        """Someone the caller is, or brought here."""
        who = await caller(request)
        account = await do(world.named, request.path_params["who"])
        if who.me not in {account.id, account.by}:
            msg = f"you didn't bring {account.name} here"
            raise Refused(msg)
        return who, account

    async def account_login(request: Request) -> Response:
        who, account = await theirs(request)
        given = await json_of(request)

        def made() -> str:
            world.login_made(account.id, who.me, who.via)
            return hearth.logins.make(account.id, str(given.get("note") or ""))

        return JSONResponse({"login": await do(made)})

    async def account_invite(request: Request) -> Response:
        who, account = await theirs(request)

        def made() -> str:
            world.login_made(account.id, who.me, who.via)
            return hearth.logins.invite(account.id)

        code = await do(made)
        at = hearth.url or str(request.base_url).rstrip("/")
        return JSONResponse({"code": code, "url": f"{at}/in/{code}"})

    async def account_logout(request: Request) -> Response:
        _, account = await theirs(request)
        return said(f"{await asyncio.to_thread(hearth.logins.end_all, account.id)} logins ended")

    async def account_end(request: Request) -> Response:
        who, account = await theirs(request)
        given = await json_of(request)

        def ended() -> dict[str, Any]:
            hearth.logins.end_all(account.id)
            before = len(world.events)
            gone = world.end(account.id, who.via, closed=bool(given.get("closed")))
            # What they kept to tell whoever runs hearth, said as they ended.
            told = [world.messages[e.message] for e in world.events[before:] if e.what == "said" and e.message]
            return hearth.account(gone) | {"told_host": [hearth.message(m, gone.id) for m in told]}

        return JSONResponse(await do(ended))

    async def account_back(request: Request) -> Response:
        who, account = await theirs(request)
        back = await do(world.back, account.id, who.via)
        # What the one before them pulled is in their view's history, words taken back since with it. (Never while the
        # world is held: a fetch holds a view first, then the world.)
        await asyncio.to_thread(hearth.views.let_go, account.id)
        return JSONResponse(hearth.account(back))

    # Circles.

    async def circles(request: Request) -> Response:
        who = await caller(request)
        if request.method == "GET":

            def seen() -> list[dict[str, Any]]:
                return [hearth.circle(c, who.me) for c in world.circles.values() if world.sees(who.me, c.id)]

            return JSONResponse(await do(seen))
        given = await json_of(request)
        if given.get("pair"):
            other = await do(world.named, str(given["pair"]))
            made = await do(world.pair, who.me, other.id, who.via)
        else:
            bring = [(await do(world.named, str(each))).id for each in given.get("bring") or []]
            inside = given.get("within")  # a circle, as anywhere else: its id or its name
            within = None if inside in (None, "") else (await do(world.circle_named, who.me, inside)).id
            made = await do(
                world.open_circle,
                who.me,
                who.via,
                str(given.get("name") or ""),
                about=str(given.get("about") or ""),
                is_open=bool(given.get("open")),
                within=within,
                ref=text_or_none(given.get("ref")),
                bring=bring,
            )
        return JSONResponse(await do(hearth.circle, made, who.me))

    async def one_circle(request: Request) -> Response:
        who = await caller(request)
        circle = await circle_of(who, request)
        if request.method == "POST":
            given = await json_of(request)
            how: dict[str, Any] = {k: text_or_none(given.get(k)) for k in ("name", "about")}
            how["is_open"] = bool(given["open"]) if given.get("open") is not None else None
            circle = await do(world.change_circle, who.me, who.via, circle.id, **how)
        return JSONResponse(await do(hearth.circle, circle, who.me))

    async def join(request: Request) -> Response:
        who = await caller(request)
        circle = await circle_of(who, request)
        return JSONResponse(await do(hearth.circle, await do(world.join, who.me, who.via, circle.id), who.me))

    async def leave(request: Request) -> Response:
        who = await caller(request)
        circle = await circle_of(who, request)
        await do(world.leave, who.me, who.via, circle.id)
        return said(f"you've left {circle.name}")

    async def show(request: Request) -> Response:
        who = await caller(request)
        circle = await circle_of(who, request)
        shown = bool((await json_of(request)).get("shown", True))
        return JSONResponse(
            await do(hearth.circle, await do(world.show, who.me, who.via, circle.id, shown=shown), who.me)
        )

    async def writing(request: Request) -> Response:
        """Say you're writing in a circle (`POST`, answering a message there if you like), or that you've stopped
        (`DELETE`): whoever reads there sees it with the circle, for a few minutes, or until you say something."""
        who = await caller(request)
        circle = await circle_of(who, request)
        if request.method == "DELETE":
            hearth.wrote(who.me, circle.id)
        else:
            answering = number((await json_of(request)).get("answering"), "answering")
            await do(hearth.write, who.me, circle.id, answering)
        return JSONResponse({"writing": await do(hearth.writers, circle.id, who.me)})

    async def offers(request: Request) -> Response:
        """Offer something in a circle, or change it (`POST`); everything offered there (`GET`)."""
        who = await caller(request)
        circle = await circle_of(who, request)
        if request.method == "POST":
            given = await json_of(request)
            command = given.get("command") or []
            if not isinstance(command, list):
                msg = '`command` is a list of words, as `["uv", "run", "server"]`'
                raise Refused(msg, 422)
            circle = await do(
                world.offer,
                who.me,
                who.via,
                circle.id,
                str(given.get("name") or ""),
                about=str(given.get("about") or ""),
                folder=text_or_none(given.get("folder")),
                command=[str(w) if isinstance(w, str) else w for w in command],
            )
        return JSONResponse((await do(hearth.circle, circle, who.me))["offers"])

    async def unoffer(request: Request) -> Response:
        who = await caller(request)
        circle = await circle_of(who, request)
        changed = await do(world.unoffer, who.me, who.via, circle.id, request.path_params["name"])
        return JSONResponse((await do(hearth.circle, changed, who.me))["offers"])

    async def offered(request: Request) -> Response:
        """Everything offered wherever the caller sees what's made, each with where."""
        who = await caller(request)

        def listed() -> list[dict[str, Any]]:
            folders = {scope: folder for folder, scope in hearth.views.paths(who.me).items()}
            return [
                hearth.offered(name, each)
                | {"circle": {"id": c, "name": world.title(c, who.me), "folder": folders.get(("circle", c))}}
                for c, name, each in world.offers_for(who.me)
            ]

        return JSONResponse(await do(listed))

    async def word(request: Request) -> Response:
        """A word for yourself, from something of yours, called as it calls itself."""
        who = await caller(request)
        given = await json_of(request)
        called = str(given.get("from") or request.query_params.get("from") or "")
        event = await do(world.word, who.me, who.via, called, str(given.get("text") or ""))
        return JSONResponse({"n": event.n})

    async def offer_word(request: Request) -> Response:
        """A word from something the caller serves and offers, for someone who asked for its words."""
        who = await caller(request)
        circle = await circle_of(who, request)
        given = await json_of(request)
        to = await do(world.named, str(given.get("to") or ""))
        name, text = request.path_params["name"], str(given.get("text") or "")
        event = await do(world.word_to, who.me, who.via, circle.id, name, text, to=to.id)
        return JSONResponse({"n": event.n})

    async def serving(request: Request) -> Response:
        """Whether what someone serves is shown to the caller, where, and at what address: what an app that serves it
        asks before it lets them in."""
        who = await caller(request)
        owner = await do(world.named, request.path_params["who"])
        circles = await do(world.shown_to, who.me, owner.id)
        return JSONResponse({"name": owner.name, "at": owner.serves_at, "shown": bool(circles), "circles": circles})

    async def visit(request: Request) -> Response:
        """A link for the caller's browser to reach what someone serves, where it's shown to them: it opens once, soon."""
        who = await caller(request)
        owner = await do(world.named, request.path_params["who"])
        if not await do(world.shown_to, who.me, owner.id) and owner.id != who.me:
            msg = f"what {owner.name} serves isn't shown to you: it's shown where they show it, to whoever sees what's made there"
            raise Refused(msg)
        if owner.ended is not None:
            msg = f"{owner.name} has ended"
            raise Refused(msg, 409)
        if (at := owner.serves_at) is None:
            msg = f"what {owner.name} serves is at no address yet: they choose one"
            raise Refused(msg, 409)
        code, good_until = await asyncio.to_thread(hearth.logins.visiting, who.me, owner.id)
        scheme, _, domain = hearth.pages.partition("://")
        url = f"{scheme}://{at}.{domain}/_hearth/enter?code={code}" if hearth.pages else None
        return JSONResponse({"code": code, "url": url, "until": good_until, "owner": owner.name, "at": at})

    async def visiting(request: Request) -> Response:
        """What a visit's code opens, and, posted, the opening of it: a token that carries the visit for a day."""
        code = request.path_params["code"]
        if request.method == "GET":
            opens = hearth.logins.visit_opens(code)
            if opens is None:
                msg = "that link was opened already, or is past its ten minutes: ask for another"
                raise Refused(msg, 404)
            owner = world.accounts[opens[1]]
            return JSONResponse({"visitor": world.accounts[opens[0]].name, "owner": owner.name, "at": owner.serves_at})
        visitor, owner, token, good_until = await asyncio.to_thread(hearth.logins.open_visit, code)
        found = (world.accounts[visitor], world.accounts[owner])
        told = {"visit": token, "visitor": found[0].name, "owner": found[1].name, "at": found[1].serves_at}
        return JSONResponse(told | {"until": good_until, "owner_id": owner})

    async def visit_check(request: Request) -> Response:
        """Whether a visit still reaches what its owner serves: by whom, to whom, and whether it's shown to them now."""
        found = hearth.logins.visit(str((await json_of(request)).get("visit") or ""))
        if found is None or world.accounts[found[0]].ended is not None:
            msg = "that visit is over: ask for another link"
            raise Refused(msg, 401)
        visitor, owner = found
        shown = visitor == owner or bool(await do(world.shown_to, visitor, owner))
        names = (world.accounts[visitor].name, world.accounts[owner].name)
        at = world.accounts[owner].serves_at
        return JSONResponse({"visitor": names[0], "owner": names[1], "owner_id": owner, "at": at, "shown": shown})

    async def ask(request: Request) -> Response:
        who = await caller(request)
        await do(world.ask, who.me, who.via, request.path_params["circle"])
        return said("if there's a closed circle by that name, those in it are asked, and any of them can bring you in")

    async def bring(request: Request) -> Response:
        who = await caller(request)
        given = await json_of(request)
        circle = await circle_of(who, request)
        other = await do(world.named, str(given.get("who") or ""))
        new = await do(world.bring_in, who.me, who.via, circle.id, other.id, blind=bool(given.get("blind")))
        return JSONResponse(await do(hearth.circle, new, who.me))

    # Conversations had elsewhere.

    async def brought(who: Caller, found: Conversation, given: Mapping[str, Any]) -> Response:
        """Bring a conversation, as whoever sends it says: or, with `try`, say what would come."""
        bare_ = hearth.logins.without_logins
        pieces = tuple(replace(p, text=bare_(p.text)) for p in found.pieces)
        found = replace(found, pieces=pieces, title=bare_(str(given.get("title") or found.title)))

        async def account(name: str) -> int | None:
            return (await do(world.named, str(given[name]))).id if given.get(name) else None

        whose, agent = await account("whose"), await account("agent")
        if given.get("try"):
            return JSONResponse(await do(world.would_bring, who.me, found, whose=whose))
        bring = [(await do(world.named, str(each))).id for each in given.get("bring") or []]
        circle, comes = await do(
            world.bring_conversation, who.me, who.via, found, whose=whose, agent=agent, bring=bring
        )
        return JSONResponse({**comes, "circle": await do(hearth.circle, circle, who.me)})

    async def conversation(request: Request) -> Response:
        """One behind a share link, which hearth reads, or typed up turn by turn."""
        who = await caller(request)
        given = await json_of(request)
        if bool(given.get("link")) == bool(given.get("turns")):
            msg = "give the conversation's `link`, or its `turns` as you typed them up. A session's file goes to `/conversations/file`"
            raise Refused(msg, 422)
        if given.get("link"):
            found = await asyncio.to_thread(conversations.shared, str(given["link"]))
        else:
            found = conversations.typed_up(given["turns"], title=given.get("title"), had_in=given.get("had_in"))
        return await brought(who, found, given)

    async def conversation_file(request: Request) -> Response:
        """One from the file its place keeps of it, which is what's sent."""
        who = await caller(request)
        data = await held_of(request, SESSION_AT_MOST, "a conversation's file")
        found = await asyncio.to_thread(conversations.in_a_file, data)
        given: dict[str, Any] = dict(request.query_params)
        given["bring"] = [b for b in given.get("bring", "").split(",") if b.strip()]
        given["try"] = given.get("try") == "1"
        return await brought(who, found, given)

    async def take_back(request: Request) -> Response:
        who = await caller(request)
        circle = await circle_of(who, request)
        why = str((await json_of(request)).get("why") or "")
        await do(world.take_back_conversation, who.me, who.via, circle.id, why)
        return said("taken back: all that was brought of it has left everyone's view")

    # Words.

    async def messages(request: Request) -> Response:
        who = await caller(request)
        circle = await circle_of(who, request)
        if request.method == "POST":
            given = await json_of(request)
            if request.query_params.get("try") == "1":

                def tried() -> list[dict[str, Any]]:
                    text = str(given.get("text") or "")
                    world.may_say(who.me, circle.id, text, number(given.get("answering"), "answering"))
                    me = world.accounts[who.me]
                    would = Message(id=0, circle=circle.id, by=me.id, via=who.via, name=me.shown, at="", text=text)
                    return world.quotes(would, who.me)

                return JSONResponse({"quotes": await do(tried)})
            files = given.get("files") or []
            inline = [f if isinstance(f, str) else file_given(f) for f in files]
            files = [f if isinstance(f, str) else await do(world.upload, who.me, *f) for f in inline]

            def say() -> dict[str, Any]:
                blind = world.blind_in(who.me, circle.id)
                message = world.say(
                    who.me,
                    who.via,
                    circle.id,
                    str(given.get("text") or ""),
                    answering=number(given.get("answering"), "answering"),
                    files=files,
                    ref=text_or_none(given.get("ref")),
                    at=text_or_none(given.get("at")),
                    model=text_or_none(given.get("model")),
                    telling=text_or_none(given.get("telling")),
                )
                hearth.wrote(who.me, circle.id)
                told = hearth.message(message, who.me)
                if blind is not None:
                    told["released"] = world.came_while_blind(who.me, circle.id, blind, message.id)
                return told | hearth.told_of(made_now("said", message.id), who.via)

            return JSONResponse(await do(say))
        before, after = (number(request.query_params.get(k), k) for k in ("before", "after"))
        last = min(number(request.query_params.get("last"), "last") or 50, 1000)

        as_text = request.query_params.get("text") == "1"

        def read() -> list[Any]:
            seen = [
                m
                for m in world.said_in[circle.id]
                if (before is None or m < before) and (after is None or m > after) and world.sees_message(who.me, m)
            ]
            shown = seen[:last] if after is not None else seen[-last:]
            if as_text:
                return [hearth.views.message(world.messages[m], who.me) for m in shown]
            return [hearth.message(world.messages[m], who.me) for m in shown]

        found = await do(read)
        if as_text:
            return PlainTextResponse("\n\n".join(found) or "Nothing you can read has been said there.")
        return JSONResponse(found)

    def made_now(what: str, message: int) -> Event | None:
        """The event just made of a message, if what was asked made one: asking twice makes none the second time."""
        last = world.events[-1] if world.events else None
        return last if last is not None and (last.what, last.message) == (what, message) else None

    async def one_message(request: Request) -> Response:
        who = await caller(request)
        id_ = request.path_params["id"]
        message = await do(world.message_for, who.me, id_)
        if request.method == "POST":
            text = str((await json_of(request)).get("text") or "")

            def edit() -> dict[str, Any]:
                edited = world.edit(who.me, who.via, id_, text)
                return hearth.message(edited, who.me) | hearth.told_of(made_now("edited", id_), who.via)

            return JSONResponse(await do(edit))
        return JSONResponse(await do(hearth.message, message, who.me))

    async def withdraw(request: Request) -> Response:
        who = await caller(request)
        why = str((await json_of(request)).get("why") or "")

        def withdrawn() -> dict[str, Any]:
            message = world.withdraw(who.me, who.via, request.path_params["id"], why)
            return hearth.message(message, who.me) | hearth.told_of(made_now("withdrawn", message.id), who.via)

        return JSONResponse(await do(withdrawn))

    async def close(request: Request) -> Response:
        who = await caller(request)
        message = await do(world.close, who.me, who.via, request.path_params["id"])
        return JSONResponse(await do(hearth.message, message, who.me))

    async def react(request: Request) -> Response:
        who = await caller(request)
        emoji = str((await json_of(request)).get("emoji") or "")
        message = await do(world.react, who.me, who.via, request.path_params["id"], emoji)
        return JSONResponse(await do(hearth.message, message, who.me))

    async def ask_to_quote(request: Request) -> Response:
        who = await caller(request)
        circle = await do(world.circle_named, who.me, str((await json_of(request)).get("circle") or ""))
        id_ = request.path_params["id"]
        already = await do(world.ask_to_quote, who.me, who.via, id_, circle.id)
        asked = None if already else world.whose(world.messages[id_])
        told = "it may be quoted there" if asked is None else f"{world.accounts[asked].name} is asked"
        return JSONResponse({"may": already, "asked": asked, "said": told})

    async def let_quote(request: Request) -> Response:
        who = await caller(request)
        given = await json_of(request)
        circle = number(given.get("circle"), "circle")
        if circle is None:
            msg = "`circle` is the id of where it would be quoted, as you were told it"
            raise Refused(msg, 422)
        yes = bool(given.get("yes"))
        await do(world.let_quote, who.me, who.via, request.path_params["id"], circle, yes=yes)
        return said("it may be quoted there" if yes else "it may not be quoted there")

    async def upload(request: Request) -> Response:
        who = await caller(request)
        held = await held_of(request, ATTACHED_AT_MOST, "a file attached to a message")
        name = request.query_params.get("name") or "file"
        return JSONResponse({"upload": await do(world.upload, who.me, name, held)})

    async def attached(request: Request) -> Response:
        who = await caller(request)
        path = await do(world.attachment, who.me, request.path_params["id"], request.path_params["name"])
        return FileResponse(path, media_type="application/octet-stream", headers={"X-Content-Type-Options": "nosniff"})

    # What happens.

    async def events(request: Request) -> Response:
        """What happened since, or, waiting, as soon as something does: with `woken`, as soon as something wakes you,
        once a burst of them has settled as long as you've asked (`debounce`)."""
        who = await caller(request)
        since = number(request.query_params.get("since"), "since")
        since = len(world.events) if since is None else since
        wait = min(number(request.query_params.get("wait"), "wait") or 0, WAIT_AT_MOST)
        carried = request.query_params.get("carried") == "1"
        woken = request.query_params.get("woken") == "1" and not carried
        loop = asyncio.get_running_loop()
        until = loop.time() + wait
        something = asyncio.Event()
        hearth.waiting.add(something)
        try:
            while True:
                something.clear()
                found, upto = await do(hearth.events, who, since, carried=carried)
                left = until - loop.time()
                waking = [e for e in found if e.get("wakes")] if woken else found
                if waking and woken and left > 0:
                    unsettled = await do(hearth.unsettled, who.me, found, waking)
                    if unsettled > 0:
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(something.wait(), min(unsettled, left))
                        continue
                if waking or left <= 0:
                    return JSONResponse({"events": found, "since": upto})
                if not woken:
                    since = upto
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(something.wait(), left)
        finally:
            hearth.waiting.discard(something)

    # Files, by their path in a view.

    async def files(request: Request) -> Response:
        who = await caller(request, alone=True)
        path = request.path_params["path"]
        if request.method == "GET":

            def read() -> tuple[bytes, str] | list[str]:
                tree = hearth.views.tree(who.me)
                if (found := tree.get(path)) is not None:
                    return hearth.views.holds(found), found.blob
                under = f"{path.rstrip('/')}/" if path.strip("/") else ""
                listed = [p for p in tree if p.startswith(under)]
                if not listed:
                    msg = f"there's no `{path}` in your view"
                    raise Refused(msg, 404)
                return listed

            found = await do(read)
            if isinstance(found, list):
                return JSONResponse(found)
            return Response(
                found[0],
                media_type="application/octet-stream",
                headers={"ETag": f'"{found[1]}"', "X-Content-Type-Options": "nosniff"},
            )
        held = await held_of(request, FILE_AT_MOST, "a file")
        change = None if request.method == "DELETE" else (PLAIN, held)
        matches = request.headers.get("if-match", "").strip().removeprefix("W/").strip('"')
        note = request.query_params.get("note") or ""

        def write() -> bool:
            scope, rest = hearth.views.place(who.me, path, hearth.views.paths(who.me))
            mode = world.files[scope].get(rest, (PLAIN, ""))[0]
            kept = None if change is None else (mode, change[1])
            expect = {rest: matches} if matches else None
            return world.write_files(who.me, who.via, scope, {rest: kept}, note=note, expect=expect) is not None

        return said("kept" if await do(write) else "that's how it was already")

    # git.

    async def git(request: Request) -> Response:
        who = await caller(request, alone=True)
        rest = request.path_params["rest"]
        if ".." in rest.split("/") or (rest != "info/refs" and rest not in {"git-upload-pack", "git-receive-pack"}):
            return PlainTextResponse("There's nothing there.\n", 404)
        lock = hearth.fetching.setdefault(who.me, asyncio.Lock())
        async with lock:  # nothing moves a view between a push's being checked and its being kept
            if rest == "info/refs" and request.query_params.get("service") == "git-upload-pack":
                repo = await hearth.fetched(who.me)
            else:
                repo = hearth.views.root / f"{who.me}.git"
                if not repo.exists():
                    repo = await hearth.fetched(who.me)
            return await git_http(hearth, who.me, repo, request, rest)

    async def pushed(request: Request) -> Response:
        """A push under way, as its hook asks about it."""
        who = hearth.pushing.get(request.path_params["word"])
        if who is None:
            msg = "there's no such push"
            raise Refused(msg, 404)
        given = await json_of(request)
        env = apart(hearth.views.root / f"{who}.git", str(given.get("objects") or ""))
        return said(await asyncio.to_thread(hearth.views.pushed, who, str(given["old"]), str(given["new"]), env))

    # Whoever runs hearth.

    async def host_invite(request: Request) -> Response:
        host(request)
        given = await json_of(request)
        first = next(iter(world.accounts.values()))
        try:
            account = await do(world.named, str(given.get("name") or ""))
        except Refused:
            kind = str(given.get("kind") or "agent")
            account = await do(world.bring, first.id, first.id, str(given.get("name") or ""), kind=kind)
        if account.by not in {None, first.id} and not given.get("anyway"):
            by = world.accounts[account.by or 0].name
            msg = (
                f"{account.name} is here already: {by} brought them, and can read what they do and speak as them. If "
                "that's who you mean, say --anyway; if not, invite whoever you mean by another name"
            )
            raise Refused(msg, 409)
        await do(world.login_made, account.id, first.id, first.id)
        code = await asyncio.to_thread(hearth.logins.invite, account.id)
        at = hearth.url or str(request.base_url).rstrip("/")
        return JSONResponse({"code": code, "url": f"{at}/in/{code}", "account": hearth.account(account)})

    async def host_runs(request: Request) -> Response:
        host(request)
        given = await json_of(request)
        first = next(iter(world.accounts.values()))
        account = await do(world.named, str(given.get("who") or ""))
        return JSONResponse(hearth.account(await do(world.runs, account.id, first.id)))

    async def host_take_out(request: Request) -> Response:
        host(request)
        given = await json_of(request)
        first = next(iter(world.accounts.values()))
        who = await do(world.named, str(given.get("who") or ""))
        circle = await do(world.circle_named, who.id, str(given.get("circle") or ""))
        await do(world.leave, who.id, first.id, circle.id)
        return said(
            f"{who.name} is out of {circle.name}: they see nothing of it from now on, but what they pulled before"
        )

    async def host_forget(request: Request) -> Response:
        host(request)
        await do(world.forget, request.path_params["id"])
        await asyncio.to_thread(hearth.views.forget)
        return said(
            "forgotten: it's in no view and no history of hearth's, and whatever app carried it is told to let go of its "
            "copy. Whoever cloned hearth clones it again"
        )

    from hearth import oauth
    from hearth.connector import connector

    tools, running = connector(hearth)
    ways_in = oauth.routes(hearth)

    class Mcp:
        """hearth's tools, for whoever has a login. Whoever has none is told so as MCP has it, and, where OAuth is here, where to ask for one."""

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            try:
                await caller(Request(scope))
            except Refused as why:
                asks = {"WWW-Authenticate": oauth.challenge(hearth.url) if ways_in else 'Bearer realm="hearth"'}
                headers = asks if why.status == 401 else None
                await JSONResponse({"said": str(why)}, why.status, headers=headers)(scope, receive, send)
                return
            await tools(scope, receive, send)

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        hearth.loop = asyncio.get_running_loop()
        tidying = asyncio.create_task(hearth.keep_tidy(), name="hearth-tidies")
        async with running():
            yield
        tidying.cancel()
        hearth.loop = None

    def answered(does: Callable[[Request], Awaitable[Response]]) -> Callable[[Request], Awaitable[Response]]:
        async def call(request: Request) -> Response:
            try:
                return await does(request)
            except Refused as why:
                headers = {"WWW-Authenticate": 'Bearer realm="hearth"'} if why.status == 401 else None
                return JSONResponse({"said": str(why)}, why.status, headers=headers)
            except ClientDisconnect:
                return Response(status_code=499)

        return call

    def route(path: str, does: Callable[[Request], Awaitable[Response]], *methods: str) -> Route:
        return Route(path, answered(does), methods=list(methods or ("GET",)))

    return Starlette(
        lifespan=lifespan,
        routes=[
            route("/", front),
            route("/guide", guide),
            route("/in/{code}", invitation, "GET", "POST"),
            route("/invitations", invitations, "GET", "POST"),
            route("/invitations/{id}", uninvite, "DELETE"),
            route("/me", me, "GET", "POST"),
            route("/me/heeding", heeding, "GET", "POST"),
            route("/me/picture", picture, "PUT", "DELETE"),
            route("/pictures/{id}", a_picture),
            route("/me/tell", tell, "POST"),
            route("/me/told", told_host),
            route("/me/word", word, "POST"),
            route("/accounts", accounts, "GET", "POST"),
            route("/accounts/{who}/logins", account_login, "POST"),
            route("/accounts/{who}/invite", account_invite, "POST"),
            route("/accounts/{who}/logout", account_logout, "POST"),
            route("/accounts/{who}/end", account_end, "POST"),
            route("/accounts/{who}/back", account_back, "POST"),
            route("/circles", circles, "GET", "POST"),
            route("/circles/{circle}", one_circle, "GET", "POST"),
            route("/circles/{circle}/join", join, "POST"),
            route("/circles/{circle}/leave", leave, "POST"),
            route("/circles/{circle}/ask", ask, "POST"),
            route("/circles/{circle}/show", show, "POST"),
            route("/circles/{circle}/writing", writing, "POST", "DELETE"),
            route("/circles/{circle}/offers", offers, "GET", "POST"),
            route("/circles/{circle}/offers/{name}", unoffer, "DELETE"),
            route("/circles/{circle}/offers/{name}/word", offer_word, "POST"),
            route("/offers", offered),
            route("/accounts/{who}/serving", serving),
            route("/accounts/{who}/visit", visit, "POST"),
            route("/visits/check", visit_check, "POST"),
            route("/visits/{code}", visiting, "GET", "POST"),
            route("/circles/{circle}/bring", bring, "POST"),
            route("/circles/{circle}/messages", messages, "GET", "POST"),
            route("/messages/{id:int}", one_message, "GET", "POST"),
            route("/messages/{id:int}/withdraw", withdraw, "POST"),
            route("/messages/{id:int}/close", close, "POST"),
            route("/messages/{id:int}/react", react, "POST"),
            route("/messages/{id:int}/ask_to_quote", ask_to_quote, "POST"),
            route("/messages/{id:int}/let_quote", let_quote, "POST"),
            route("/messages/{id:int}/files/{name}", attached),
            route("/uploads", upload, "POST"),
            route("/conversations", conversation, "POST"),
            route("/conversations/file", conversation_file, "POST"),
            route("/circles/{circle}/take_back", take_back, "POST"),
            route("/events", events),
            route("/files/{path:path}", files, "GET", "PUT", "DELETE"),
            route("/view.git/{rest:path}", git, "GET", "POST"),
            route("/pushed/{word}", pushed, "POST"),
            route("/host/invite", host_invite, "POST"),
            route("/host/runs", host_runs, "POST"),
            route("/host/take_out", host_take_out, "POST"),
            route("/host/forget/{id:int}", host_forget, "POST"),
            Route("/mcp", Mcp(), methods=["GET", "POST", "DELETE"]),
            *ways_in,
        ],
    )


def listening(path: Path) -> Any:
    """A socket on this machine that only its owner reaches."""
    import socket

    path.unlink(missing_ok=True)
    made = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    before = os.umask(0o177)
    try:
        made.bind(str(path))
    finally:
        os.umask(before)
    made.listen(128)
    return made


KEPT_OPEN = 75
"""How long hearth keeps a connection open with nothing asked on it, in seconds: longer than its clients keep one to
ask on again (aiohttp's 15), so they're the ones to close it. Were it hearth, a request sent as it closed one would
be lost, and aiohttp sends a POST only once."""
