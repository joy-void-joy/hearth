"""Spotify, as each person lends their own: connected from Discord, offered where they choose, and theirs to take back.

`wick.spotctl` does all that's Spotify's: it logs someone in, in two steps, so it can happen in their browser and not on
this machine, and it's the MCP server agents get. Each login has a folder of its own (`folder_of`), and nothing reads
another's: whoever runs hearth connects theirs here as anyone does.

An offer of it is the person's own, on hearth (`spotify-<their name>`), and wick runs what it names with their login,
outside every room, for each who takes it. A login that only looks asks Spotify for no more than that, so it's Spotify
that refuses the rest.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from wick.config import Config
from wick.hearth import Refused
from wick.offering import KEPT_FROM_IT
from wick.store import Person

log = logging.getLogger("wick.spotify")

BEGUN_FOR = 600.0
"""How long a login begun may take to end, in seconds: Spotify's own code lasts about as long."""
ANSWERS_WITHIN = 60.0
NOWHERE = "http://127.0.0.1:8899/callback"
"""Where Spotify leads whoever agrees, where hearth has no address of its own for their browser: nothing answers there,
and they give back the address it led to."""
CONNECT = "connect"
"""The part before the pages' domain where people connect what's theirs (`wick.web.Visitors.connect`): always wick's own,
whatever any agent goes by."""


@dataclass(frozen=True)
class Connected:
    """Whose Spotify it is, by the name it shows, and whether it may play and change things."""

    shown: str
    can_change: bool


@dataclass(frozen=True)
class Begun:
    """A login someone began, held here alone, and never written down."""

    at: float
    person: Person
    account: int
    ticket: str
    """What the link they were given opens: it says whose this is, and that they're the one who went on from there."""
    can_change: bool
    attempt: Mapping[str, str]
    """What proves it's the same login that ends."""

    @property
    def lapsed(self) -> bool:
        return time.monotonic() - self.at > BEGUN_FOR


def offered_as(name: str) -> str:
    """What someone's is offered as: within what a server may be called."""
    return f"spotify-{re.sub(r'[^A-Za-z0-9_-]+', '-', name).strip('-') or 'someone'}"[:32].rstrip("-")


class Spotify:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.begun: dict[int, Begun] = {}
        """The login each account has begun, and not ended yet."""

    @property
    def redirect(self) -> str:
        """Where Spotify leads whoever agrees, as an app has to name it beforehand: a page of wick's, where people's
        browsers reach it, and otherwise nowhere."""
        scheme, _, domain = self.config.pages_url.partition("://")
        return f"{scheme}://{CONNECT}.{domain}/spotify" if domain else NOWHERE

    @property
    def lands(self) -> bool:
        """Whether that's a page, which ends the login itself."""
        return self.redirect != NOWHERE

    def begun_by(self, ticket: str) -> Begun | None:
        """The login a link opens, while it may still end."""
        found = next((b for b in self.begun.values() if hmac.compare_digest(b.ticket.encode(), ticket.encode())), None)
        return found if found is not None and not found.lapsed else None

    def folder_of(self, account: int) -> Path:
        return self.config.data / "spotify" / str(account)

    def connected(self, account: int) -> Connected | None:
        folder = self.folder_of(account)
        if not (folder / "session.json").exists():
            return None
        try:
            kept = json.loads((folder / "whose.json").read_text())
            return Connected(str(kept["shown"]), bool(kept["can_change"]))
        except OSError, ValueError, KeyError:
            return None

    def env(self, account: int, whose: str) -> dict[str, str]:
        return {"SPOTIFY_FOLDER": str(self.folder_of(account)), "SPOTIFY_WHOSE": whose}

    def command(self, program: str) -> list[str]:
        """What runs `login` or `server`, of `wick.spotctl`."""
        return [sys.executable, "-m", f"wick.spotctl.{program}"]

    async def run(self, account: int, args: Sequence[str], given: Mapping[str, str] | None = None) -> dict[str, Any]:
        """Log in or out with an account's folder, and return what that says, or refuse with why it couldn't."""
        folder = self.folder_of(account)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        env = {k: v for k, v in os.environ.items() if k not in KEPT_FROM_IT} | {"SPOTIFY_FOLDER": str(folder)}
        running = await asyncio.create_subprocess_exec(
            *self.command("login"),
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            said, wrong = await asyncio.wait_for(
                running.communicate(json.dumps(dict(given)).encode() if given else b""), ANSWERS_WITHIN
            )
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                running.kill()
            msg = "Spotify didn't answer in time: try again in a moment"
            raise Refused(msg) from None
        if running.returncode != 0:
            why = wrong.decode(errors="replace").strip().splitlines()
            told = next((line.removeprefix("spotctl: ") for line in reversed(why) if line.startswith("spotctl: ")), "")
            if not told:
                log.warning("a Spotify login failed: %s", wrong.decode(errors="replace")[-1000:])
            raise Refused((told or "that failed, and wick's log says more of why").rstrip("."))
        return json.loads(said)

    async def begin(self, person: Person, account: int, *, can_change: bool, client_id: str | None) -> str:
        """Begin a login for someone, and return what they open: the page here that says whose it is and goes on to
        Spotify, or, where there's none, Spotify's own. It replaces one they'd begun."""
        client = (client_id or self.config.spotify_client_id).strip()
        if not client:
            msg = (
                "hearth has no Spotify app of its own to log in through, so it takes one of yours: make it at "
                f"<https://developer.spotify.com/dashboard>, with `{self.redirect}` as its redirect, and give its client ID"
            )
            raise Refused(msg)
        if not re.fullmatch(r"[A-Za-z0-9]{1,64}", client):
            msg = "that isn't a Spotify app's client ID: it's 32 letters and digits, from the app's page in Spotify's dashboard"
            raise Refused(msg)
        asked = ["begin", "--client-id", client, "--redirect", self.redirect, *([] if can_change else ["--read-only"])]
        attempt = await self.run(account, asked)
        ticket = secrets.token_urlsafe(24)
        self.begun[account] = Begun(time.monotonic(), person, account, ticket, can_change, attempt)
        return f"{self.redirect}?ticket={ticket}" if self.lands else attempt["url"]

    async def finish(self, account: int, address: str) -> Connected:
        """End the login someone began, with the address they landed on."""
        begun = self.begun.get(account)
        if begun is None or begun.lapsed:
            self.begun.pop(account, None)
            msg = "you've no login under way, or it's past its ten minutes: `/spotify connect` begins one"
            raise Refused(msg)
        me = await self.run(account, ["finish"], {**begun.attempt, "address": address[:4000]})
        self.begun.pop(account, None)
        now = Connected(str(me.get("display_name") or me.get("id") or "someone"), bool(me["can_change"]))
        kept = self.folder_of(account) / "whose.json"
        kept.write_text(json.dumps({"shown": now.shown, "can_change": now.can_change}))
        kept.chmod(0o600)
        return now

    def forget(self, account: int) -> bool:
        """Delete someone's login. Return whether there was one."""
        self.begun.pop(account, None)
        had = (self.folder_of(account) / "session.json").exists()
        shutil.rmtree(self.folder_of(account), ignore_errors=True)
        return had

    def about(self, whose: str, now: Connected) -> str:
        """What whoever may take it is told of it."""
        may = (
            "It can also play, queue and change things: what plays is on their devices, and what changes is their library "
            "and playlists."
            if now.can_change
            else "It can look, and change nothing."
        )
        return (
            f"{whose}'s own Spotify, lent by {whose}: what they're playing and have played, their library, their playlists "
            f"and what they listen to most. {may} {whose} can take it back at any time."
        )
