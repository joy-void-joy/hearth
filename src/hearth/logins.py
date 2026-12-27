"""Logins: what says who's calling. Each is one account's, and is kept only as a hash.

An invitation is a code that opens once, and answers with a login: so what's
handed over, in a chat say, is worth nothing once it's been used.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hearth.world import Refused, now

INVITED_FOR = timedelta(days=3)


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class Logins:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.kept: dict[str, dict[str, dict[str, str | int]]] = {"logins": {}, "invited": {}}
        if path.exists():
            self.kept = json.loads(path.read_text())

    def _save(self) -> None:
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
        return int(found["account"]) if found else None

    def end(self, login: str) -> None:
        with self.lock:
            self.kept["logins"].pop(digest(login), None)
            self._save()

    def end_all(self, account: int) -> int:
        """End every login of an account, and every invitation to it. Return how many logins there were."""
        with self.lock:
            many = 0
            for which in ("logins", "invited"):
                theirs = [k for k, v in self.kept[which].items() if v["account"] == account]
                many += len(theirs) if which == "logins" else 0
                for each in theirs:
                    del self.kept[which][each]
            self._save()
            return many

    def invite(self, account: int) -> str:
        """A code that opens once, for a login of an account's."""
        code = secrets.token_urlsafe(18)
        until = (datetime.now(UTC) + INVITED_FOR).isoformat(timespec="seconds")
        with self.lock:
            self.kept["invited"][digest(code)] = {"account": account, "until": until}
            self._save()
        return code

    def invited(self, code: str) -> int | None:
        """Whom a code is for, while it's good."""
        found = self.kept["invited"].get(digest(code))
        if found is None or datetime.fromisoformat(str(found["until"])) < datetime.now(UTC):
            return None
        return int(found["account"])

    def open(self, code: str) -> tuple[int, str]:
        with self.lock:
            account = self.invited(code)
            if account is None:
                msg = "that invitation was opened already, or is past its three days: ask whoever sent it for another"
                raise Refused(msg, 404)
            del self.kept["invited"][digest(code)]
        return account, self.make(account, "from an invitation")
