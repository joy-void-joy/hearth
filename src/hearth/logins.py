"""Logins: what says who's calling. Each is one account's, and is kept only as a hash.

An invitation is a code that opens once, and answers with a login: so what's
handed over, in a chat say, is worth nothing once it's been used. It's for an
account that's here, or for someone new, who's brought here as they open it: so
one nobody opens leaves nobody behind.

A client that comes in by OAuth, claude.ai's connector say, has a connection: a
login that lasts a day, and a renewal it's exchanged for the next one with. Both
end together, as every way in of that account's does.

A visit is someone's browser reaching what another serves: a code that opens
once, soon, and answers with a token good for a day, for that one account's
served things alone. It opens nothing else here, and ends with the rest.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hearth.world import Refused, now

INVITED_FOR = timedelta(days=3)
INVITING_AT_MOST = 20
"""How many invitations for someone new one account may have open at once."""
CONNECTED_FOR = timedelta(days=1)
"""How long a connection's login lasts, before its client renews it."""
RENEWED_WITHIN = timedelta(days=180)
STILL_GOOD = timedelta(minutes=1)
"""How long what a renewal replaces goes on working, in case the answer never reached the client."""
VISIT_OPENS_FOR = timedelta(minutes=10)
"""How long a link that opens a visit is good for: it's for whoever asked for it to open now."""
VISITS_FOR = timedelta(days=1)
"""How long a visit lasts, before its visitor asks for another link."""
CLIENTS_WAIT = timedelta(days=1)
"""How long a client that registered, and that nobody let in, is remembered."""
CLIENTS_AT_MOST = 500
"""How many of those are remembered at once: registering takes no login, so anyone may."""
SECRET = re.compile(r"[\w-]{24,}")
"""What could be a login, or an invitation's code."""


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def until(span: timedelta) -> str:
    return (datetime.now(UTC) + span).isoformat(timespec="seconds")


def past(kept: dict[str, Any]) -> bool:
    return "until" in kept and datetime.fromisoformat(kept["until"]) < datetime.now(UTC)


class Logins:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.kept: dict[str, dict[str, dict[str, Any]]] = {
            "logins": {},
            "invited": {},
            "renewals": {},
            "clients": {},
            "visiting": {},
            "visits": {},
        }
        if path.exists():
            self.kept |= json.loads(path.read_text())

    def _save(self) -> None:
        for which in ("logins", "invited", "renewals", "visiting", "visits"):
            self.kept[which] = {k: v for k, v in self.kept[which].items() if not past(v)}
        fresh = self.path.with_suffix(".new")
        fresh.touch(mode=0o600)
        fresh.write_text(json.dumps(self.kept, indent=1))
        fresh.replace(self.path)

    def make(self, account: int, note: str = "") -> str:
        """A new login for an account."""
        login = secrets.token_urlsafe(32)
        with self.lock:
            self.kept["logins"][digest(login)] = {"account": account, "at": now(), "note": note[:200]}
            self._save()
        return login

    def whose(self, login: str) -> int | None:
        found = self.kept["logins"].get(digest(login))
        return int(found["account"]) if found and not past(found) else None

    def end_all(self, account: int) -> int:
        """End every login of an account, connections included, and every invitation to it. Return how many logins there were."""
        with self.lock:
            many = 0
            for which in ("logins", "invited", "renewals", "visiting", "visits"):
                # An invitation for someone new is whoever's who gave it.
                theirs = [k for k, v in self.kept[which].items() if account in {v.get("account"), v.get("brings")}]
                many += len(theirs) if which == "logins" else 0
                for each in theirs:
                    del self.kept[which][each]
            self._save()
            return many

    def without_logins(self, text: str) -> str:
        """Words with any login or invitation of hearth's that's good still left out of them."""
        with self.lock:
            good = {k for which in ("logins", "invited", "renewals", "visiting", "visits") for k in self.kept[which]}
        return SECRET.sub(lambda found: "[a login, left out]" if digest(found[0]) in good else found[0], text)

    # Invitations.

    def invite(self, account: int) -> str:
        """A code that opens once, for a login of an account's."""
        code = secrets.token_urlsafe(18)
        with self.lock:
            self.kept["invited"][digest(code)] = {"account": account, "until": until(INVITED_FOR)}
            self._save()
        return code

    def invite_someone(self, by: int, via: int, why: str) -> str:
        """A code that opens once, for someone new, whom `by` brings: with what they say it's for."""
        code = secrets.token_urlsafe(18)
        with self.lock:
            if len(self._inviting(by)) >= INVITING_AT_MOST:
                msg = f"you have {INVITING_AT_MOST} invitations open already: take one back, or wait until it's past its three days"
                raise Refused(msg, 429)
            of = {"brings": by, "via": via, "why": why, "at": now(), "until": until(INVITED_FOR)}
            self.kept["invited"][digest(code)] = of
            self._save()
        return code

    def _inviting(self, by: int) -> dict[str, dict[str, Any]]:
        return {k: v for k, v in self.kept["invited"].items() if v.get("brings") == by and not past(v)}

    def inviting(self, by: int) -> list[dict[str, Any]]:
        """The invitations for someone new that an account has open, oldest first: each by a name that opens nothing."""
        with self.lock:
            found = [
                {"id": k[:12], "for": v["why"], "at": v["at"], "until": v["until"]}
                for k, v in self._inviting(by).items()
            ]
        return sorted(found, key=lambda each: each["at"])

    def uninvite(self, by: int, id_: str) -> None:
        with self.lock:
            found = [k for k in self._inviting(by) if k[:12] == id_]
            if not found:
                msg = "you've no such invitation open: it was opened, taken back, or is past its three days"
                raise Refused(msg, 404)
            for each in found:
                del self.kept["invited"][each]
            self._save()

    def ways_in(self, account: int) -> int:
        """How many logins and unopened invitations an account has, a connection being one."""
        with self.lock:
            logins = [v for v in self.kept["logins"].values() if v["account"] == account and not past(v)]
            renewals = [v for v in self.kept["renewals"].values() if v["account"] == account and not past(v)]
            invited = [v for v in self.kept["invited"].values() if v.get("account") == account and not past(v)]
        connections = {v["connection"] for v in (*logins, *renewals) if "connection" in v}
        return len([v for v in logins if "connection" not in v]) + len(connections) + len(invited)

    def invitation(self, code: str) -> dict[str, Any] | None:
        """What a code is for, while it's good: an `account`, or someone new, whom an account `brings`."""
        found = self.kept["invited"].get(digest(code))
        return dict(found) if found and not past(found) else None

    def claim(self, code: str, bring: Callable[[dict[str, Any]], int]) -> int:
        """Whom a code is for, opening it: nothing opens it after. Someone new is brought by `bring`, and where that's
        refused, over a name say, the code stays good."""
        with self.lock:
            found = self.invitation(code)
            if found is None:
                msg = "that invitation was opened already, or is past its three days: ask whoever sent it for another"
                raise Refused(msg, 404)
            account = int(found["account"]) if "account" in found else bring(found)
            del self.kept["invited"][digest(code)]
            self._save()
        return account

    # Visits, by someone's browser, to what another serves.

    def visiting(self, account: int, owner: int) -> tuple[str, str]:
        """A code that opens once, within minutes, for a visit of an account's to what `owner` serves. Return it, and
        until when it's good."""
        code, good_until = secrets.token_urlsafe(18), until(VISIT_OPENS_FOR)
        with self.lock:
            self.kept["visiting"][digest(code)] = {"account": account, "owner": owner, "until": good_until}
            self._save()
        return code, good_until

    def visit_opens(self, code: str) -> tuple[int, int] | None:
        """Whose visit a code opens, and to whom, while it's good, without opening it."""
        found = self.kept["visiting"].get(digest(code))
        return (int(found["account"]), int(found["owner"])) if found and not past(found) else None

    def open_visit(self, code: str) -> tuple[int, int, str, str]:
        """Open a visit's code, once: whose visit it is, to whom, the token it's carried by, and until when."""
        with self.lock:
            opens = self.visit_opens(code)
            if opens is None:
                msg = "that link was opened already, or is past its ten minutes: ask for another"
                raise Refused(msg, 404)
            del self.kept["visiting"][digest(code)]
            token, good_until = secrets.token_urlsafe(32), until(VISITS_FOR)
            self.kept["visits"][digest(token)] = {"account": opens[0], "owner": opens[1], "until": good_until}
            self._save()
        return opens[0], opens[1], token, good_until

    def visit(self, token: str) -> tuple[int, int] | None:
        """Whose visit a token carries, and to whom, while it's good."""
        found = self.kept["visits"].get(digest(token))
        return (int(found["account"]), int(found["owner"])) if found and not past(found) else None

    # Connections, by OAuth.

    def connect(self, account: int, client: str, name: str, scopes: list[str]) -> tuple[str, str]:
        """A connection for a client, as an account: its first login, and what renews it."""
        with self.lock:
            made = self._connected(account, client, name, scopes, secrets.token_hex(8))
            self._save()
        return made

    def _connected(self, account: int, client: str, name: str, scopes: list[str], connection: str) -> tuple[str, str]:
        login, renewal = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        of = {"account": account, "at": now(), "note": f"{name[:150]}, connected", "connection": connection}
        of |= {"client": client, "scopes": scopes, "pair": secrets.token_hex(8)}
        self.kept["logins"][digest(login)] = {**of, "until": until(CONNECTED_FOR)}
        self.kept["renewals"][digest(renewal)] = {**of, "until": until(RENEWED_WITHIN)}
        return login, renewal

    def connection(self, secret: str) -> dict[str, Any] | None:
        """What's kept of a connection, by its login or its renewal, while that's good."""
        for which in ("logins", "renewals"):
            found = self.kept[which].get(digest(secret))
            if found is not None and "connection" in found and not past(found):
                return {**found, "kind": which}
        return None

    def renew(self, renewal: str, scopes: list[str]) -> tuple[str, str] | None:
        """The next login of a connection, and the next thing that renews it. The two they replace end a minute later, and
        only those: a client that asks twice at once goes on with whichever answer it keeps."""
        with self.lock:
            found = self.kept["renewals"].get(digest(renewal))
            if found is None or past(found):
                return None
            soon = until(STILL_GOOD)
            for which in ("logins", "renewals"):
                for each in self.kept[which].values():
                    if each.get("pair") == found["pair"]:
                        each["until"] = min(each["until"], soon)
            name = found["note"].removesuffix(", connected")
            made = self._connected(found["account"], found["client"], name, scopes, found["connection"])
            self._save()
            return made

    def disconnect(self, secret: str) -> None:
        """End a connection, by its login or its renewal."""
        with self.lock:
            found = self.connection(secret)
            if found is None:
                return
            for which in ("logins", "renewals"):
                for key in [k for k, v in self.kept[which].items() if v.get("connection") == found["connection"]]:
                    del self.kept[which][key]
            self._save()

    # Clients that registered themselves.

    def keep_client(self, client: str, told: str) -> None:
        with self.lock:
            used = {v.get("client") for which in ("logins", "renewals") for v in self.kept[which].values()}
            waiting = {k: v for k, v in self.kept["clients"].items() if k not in used and not past(v)}
            newest = sorted(waiting, key=lambda k: waiting[k]["until"])[-CLIENTS_AT_MOST + 1 :]
            kept = {k: v for k, v in self.kept["clients"].items() if k in used or k in newest}
            self.kept["clients"] = {**kept, client: {"told": told, "until": until(CLIENTS_WAIT)}}
            self._save()

    def client(self, client: str) -> str | None:
        found = self.kept["clients"].get(client)
        return str(found["told"]) if found else None
