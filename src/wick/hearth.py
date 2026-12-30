"""hearth, as wick reaches it: through its API, with a login of wick's own, as any client does.

wick brings everyone it carries words for: each person who writes on Discord,
and each agent who lives in a room here. So it speaks as them there, and hearth
says of each message that wick carried it.

Each agent has a login of their own too, which their room reaches hearth with
(`wick.door`). wick keeps it on the machine, and it never goes into the room.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import aiohttp

log = logging.getLogger("wick.hearth")

WAITS = 50
"""How long one asking after what's new waits for something, in seconds."""


class Refused(Exception):
    """What can't be done as asked: its words say why, and what to do instead."""

    def __init__(self, why: str, status: int = 403) -> None:
        super().__init__(why)
        self.status = status


class Hearth:
    def __init__(self, socket: Path, login: str) -> None:
        self.socket = socket
        self.login = login
        self.me = 0
        """wick's own account there."""
        self.session: aiohttp.ClientSession | None = None

    def connected(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(str(self.socket), limit=0), timeout=aiohttp.ClientTimeout(total=None)
            )
        return self.session

    async def start(self) -> None:
        self.me = (await self.ask("GET", "/me"))["id"]

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()

    async def ask(
        self,
        method: str,
        path: str,
        sent: dict[str, Any] | bytes | None = None,
        *,
        by: int | None = None,
        login: str | None = None,
        query: Mapping[str, Any] | None = None,
    ) -> Any:
        """Call hearth, as `by`, someone wick brought there, or as wick itself."""
        params = {k: str(v) for k, v in (query or {}).items() if v is not None}
        if by is not None and by != self.me:
            params["as"] = str(by)
        body = sent if isinstance(sent, bytes | None) else json.dumps(sent).encode()
        headers = {"Authorization": f"Bearer {login or self.login}"}
        async with self.connected().request(
            method, f"http://hearth{path}", params=params, data=body, headers=headers
        ) as answer:
            told = await answer.read()
            if answer.status >= 500:
                msg = f"hearth failed at {method} {path}: {told.decode(errors='replace')[:300]}"
                raise RuntimeError(msg)
            found = json.loads(told)
            if answer.status >= 400:
                raise Refused(found["said"], answer.status)
            return found

    # Who's there.

    async def bring(
        self, name: str, *, kind: str, shown: str = "", model: str | None = None, ref: str | None = None
    ) -> dict[str, Any]:
        """Someone new there, under this name or one like it. The same `ref` brings the same one."""
        sent = {"name": name, "kind": kind, "shown": shown, "model": model, "ref": ref, "near": True}
        return await self.ask("POST", "/accounts", sent)

    async def login_for(self, account: int, note: str) -> str:
        return (await self.ask("POST", f"/accounts/{account}/logins", {"note": note}))["login"]

    async def rename(self, account: int, name: str) -> None:
        await self.ask("POST", "/me", {"name": name}, by=account)

    async def end(self, account: int, *, closed: bool = False) -> dict[str, Any]:
        """End an account: what they kept to tell whoever runs hearth is said as they do (`told_host`)."""
        return await self.ask("POST", f"/accounts/{account}/end", {"closed": closed})

    async def runs(self, account: int, host_login: str) -> dict[str, Any]:
        """Have an account be whoever runs hearth's, as whoever runs it says, with their own login."""
        return await self.ask("POST", "/host/runs", {"who": str(account)}, login=host_login)

    # How what's told reaches someone, and what they tell whoever runs hearth.

    async def heeding(self, account: int) -> dict[str, Any]:
        return await self.ask("GET", "/me/heeding", by=account)

    async def heed(self, account: int, **parts: Any) -> dict[str, Any]:
        """Change how what's told reaches someone; what lifting a quiet lets come is `released`."""
        return await self.ask("POST", "/me/heeding", parts, by=account)

    async def tell_host(self, account: int, telling: str, text: str, *, once_ended: bool = False) -> dict[str, Any]:
        sent = {"telling": telling, "text": text, "once_ended": once_ended}
        return await self.ask("POST", "/me/tell", sent, by=account)

    async def told_host(self, account: int) -> list[dict[str, Any]]:
        """What's told to someone as whoever runs hearth and still open."""
        return await self.ask("GET", "/me/told", by=account)

    async def close_told(self, message: int, account: int) -> dict[str, Any]:
        """Close something told to whoever runs hearth, without words, as them."""
        return await self.ask("POST", f"/messages/{message}/close", by=account)

    async def back(self, account: int) -> dict[str, Any]:
        return await self.ask("POST", f"/accounts/{account}/back")

    async def brought_by(self, account: int) -> list[int]:
        """Whoever someone brought there, who's there still."""
        everyone = await self.ask("GET", "/accounts")
        name = next(a["name"] for a in everyone if a["id"] == account)
        return [a["id"] for a in everyone if a["brought_by"] == name and a["ended"] is None]

    async def log_out(self, account: int, *, by: int | None = None) -> None:
        await self.ask("POST", f"/accounts/{account}/logout", by=by)

    async def invite(self, account: int, *, by: int | None = None) -> str:
        return (await self.ask("POST", f"/accounts/{account}/invite", by=by))["url"]

    async def invite_someone(self, by: int, why: str) -> str:
        """A way in for an agent who isn't there yet, whom `by` brings, and who names themselves."""
        return (await self.ask("POST", "/invitations", {"for": why}, by=by))["url"]

    async def invitations(self, by: int) -> dict[str, list[dict[str, Any]]]:
        """Whom someone has asked who hasn't come (`open`), and whom they brought, with how many ways in each has."""
        return await self.ask("GET", "/invitations", by=by)

    async def uninvite(self, by: int, id_: str) -> None:
        await self.ask("DELETE", f"/invitations/{quote(id_, safe='')}", by=by)

    # Circles.

    async def circles(self, by: int) -> list[dict[str, Any]]:
        return await self.ask("GET", "/circles", by=by)

    async def open_circle(
        self,
        name: str,
        *,
        by: int | None = None,
        is_open: bool = False,
        about: str = "",
        within: int | None = None,
        ref: str | None = None,
        bring: Sequence[int] = (),
    ) -> dict[str, Any]:
        sent = {"name": name, "open": is_open, "about": about, "within": within, "ref": ref, "bring": list(bring)}
        return await self.ask("POST", "/circles", sent, by=by)

    async def pair(self, one: int, other: int) -> int:
        return (await self.ask("POST", "/circles", {"pair": str(other)}, by=one))["id"]

    async def join(self, circle: int, by: int | None = None) -> None:
        await self.ask("POST", f"/circles/{circle}/join", by=by)

    async def leave(self, circle: int, by: int) -> None:
        await self.ask("POST", f"/circles/{circle}/leave", by=by)

    async def bring_in(self, circle: int, who: int, *, by: int | None = None, blind: bool = False) -> None:
        await self.ask("POST", f"/circles/{circle}/bring", {"who": str(who), "blind": blind}, by=by)

    async def ask_in(self, circle: int | str, by: int) -> None:
        await self.ask("POST", f"/circles/{quote(str(circle), safe='')}/ask", by=by)

    async def change_circle(self, circle: int, *, name: str | None = None, is_open: bool | None = None) -> None:
        await self.ask("POST", f"/circles/{circle}", {"name": name, "open": is_open})

    async def shown_as(self, account: int, shown: str) -> None:
        await self.ask("POST", "/me", {"shown": shown}, by=account)

    # Words.

    async def would_say(self, circle: int, text: str, by: int) -> list[dict[str, Any]]:
        """The words a message's quotes stand for, or a refusal of it, with nothing said."""
        tried = await self.ask("POST", f"/circles/{circle}/messages", {"text": text}, by=by, query={"try": 1})
        return tried["quotes"]

    async def say(
        self,
        circle: int,
        text: str,
        *,
        by: int | None = None,
        answering: int | None = None,
        files: Sequence[tuple[str, Path]] = (),
        ref: str | None = None,
        at: str | None = None,
        model: str | None = None,
        telling: str | None = None,
    ) -> dict[str, Any]:
        """Say something: what hearth answers says how it reaches each of those wick carries (`told`)."""
        uploads = [
            (await self.ask("POST", "/uploads", await asyncio.to_thread(f.read_bytes), by=by, query={"name": n}))[
                "upload"
            ]
            for n, f in files
        ]
        sent = {"text": text, "answering": answering, "files": uploads, "ref": ref, "at": at, "model": model}
        if telling is not None:
            sent["telling"] = telling
        return await self.ask("POST", f"/circles/{circle}/messages", sent, by=by)

    async def edit(self, message: int, text: str, by: int) -> dict[str, Any]:
        return await self.ask("POST", f"/messages/{message}", {"text": text}, by=by)

    async def withdraw(self, message: int, why: str, by: int | None = None) -> dict[str, Any]:
        return await self.ask("POST", f"/messages/{message}/withdraw", {"why": why}, by=by)

    async def react(self, message: int, emoji: str, by: int) -> dict[str, Any]:
        return await self.ask("POST", f"/messages/{message}/react", {"emoji": emoji}, by=by)

    async def message(self, message: int, by: int) -> dict[str, Any]:
        return await self.ask("GET", f"/messages/{message}", by=by)

    async def ask_to_quote(self, message: int, circle: int, by: int) -> int | None:
        """Ask whose words those are whether they may be quoted in a circle. Return whom that asks, if they need to be."""
        return (await self.ask("POST", f"/messages/{message}/ask_to_quote", {"circle": str(circle)}, by=by))["asked"]

    async def bring_conversation(
        self, by: int, *, link: str | None = None, data: bytes | None = None, bring: Sequence[int] = ()
    ) -> dict[str, Any]:
        """Bring a conversation someone had elsewhere: by its share link, or the file its place keeps of it."""
        if data is not None:
            query = {"bring": ",".join(map(str, bring))}
            return await self.ask("POST", "/conversations/file", data, by=by, query=query)
        return await self.ask("POST", "/conversations", {"link": link, "bring": [str(b) for b in bring]}, by=by)

    async def take_back_conversation(self, circle: int, by: int) -> None:
        await self.ask("POST", f"/circles/{circle}/take_back", {}, by=by)

    async def circle(self, circle: int, by: int) -> dict[str, Any]:
        return await self.ask("GET", f"/circles/{circle}", by=by)

    async def write(self, circle: int, by: int, answering: int | None) -> list[dict[str, Any]]:
        """Have someone be writing in a circle they're in: who's writing there now, them among them."""
        return (await self.ask("POST", f"/circles/{circle}/writing", {"answering": answering}, by=by))["writing"]

    async def wrote(self, circle: int, by: int) -> None:
        """Have someone not be writing in a circle any more."""
        await self.ask("DELETE", f"/circles/{circle}/writing", by=by)

    async def let_quote(self, message: int, circle: int, by: int, *, yes: bool) -> None:
        await self.ask("POST", f"/messages/{message}/let_quote", {"circle": circle, "yes": yes}, by=by)

    async def events(self, since: int | None, *, wait: float = 0) -> dict[str, Any]:
        """What happened since, where anyone wick brought sees it."""
        return await self.ask("GET", "/events", query={"since": since, "wait": wait, "carried": 1})

    # Visits, by someone's browser, to what an agent serves.

    async def visit_link(self, owner: int, visitor: int) -> dict[str, Any]:
        """A link for someone's browser to what an account serves, where it's shown to them: it opens once, soon."""
        return await self.ask("POST", f"/accounts/{owner}/visit", by=visitor)

    async def visit_opens(self, code: str) -> dict[str, Any]:
        return await self.ask("GET", f"/visits/{quote(code, safe='')}")

    async def open_visit(self, code: str) -> dict[str, Any]:
        return await self.ask("POST", f"/visits/{quote(code, safe='')}")

    async def visit_check(self, visit: str) -> dict[str, Any]:
        """Whose visit a token carries, to whom, and whether what they serve is shown to them now."""
        return await self.ask("POST", "/visits/check", {"visit": visit})

    async def write_file(self, path: str, data: bytes, note: str) -> None:
        await self.ask("PUT", f"/files/{quote(path)}", data, query={"note": note})

    async def messages(self, circle: int, by: int) -> list[dict[str, Any]]:
        """All that was said in a circle, as someone reads it."""
        found: list[dict[str, Any]] = []
        while True:
            query = {"last": 1000, "after": found[-1]["id"] if found else 0}
            some = await self.ask("GET", f"/circles/{circle}/messages", by=by, query=query)
            found += some
            if len(some) < 1000:
                return found

    async def attached(self, message: int, name: str, by: int) -> bytes:
        """A file attached to a message."""
        params = {"as": str(by)} if by != self.me else {}
        at = f"http://hearth/messages/{message}/files/{quote(name)}"
        headers = {"Authorization": f"Bearer {self.login}"}
        async with self.connected().get(at, params=params, headers=headers) as answer:
            answer.raise_for_status()
            return await answer.read()


# Running hearth, where nothing does yet.


def program() -> str:
    """hearth's own program, installed beside this one."""
    return str(Path(sys.executable).with_name("hearth"))


async def answers(socket: Path) -> bool:
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(str(socket))) as session,
            session.get("http://hearth/", timeout=aiohttp.ClientTimeout(total=5)) as answer,
        ):
            return answer.status == 200
    except aiohttp.ClientError, OSError, TimeoutError:
        return False


def left_behind(kept: Path, data: Path, proc: Path = Path("/proc")) -> int | None:
    """The hearth a wick started on `data` and didn't outlast, if it runs still: on the code it started with, which
    wick doesn't know. `kept` says which one wick started, and from which wick. One whose parent is still that wick
    isn't left behind, and one that some wick didn't start isn't wick's to stop."""
    try:
        said = json.loads(kept.read_text())
        pid, wick = int(said["hearth"]), int(said["wick"])
        running = (proc / str(pid) / "cmdline").read_bytes().split(b"\0")
        parent = int((proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[1])
    except OSError, ValueError, KeyError, TypeError, IndexError:
        return None
    ours = b"serve" in running and str(data).encode() in running and any(a.endswith(b"hearth") for a in running)
    return pid if ours and parent != wick else None


def alive(pid: int) -> bool:
    return Path(f"/proc/{pid}").exists()


def note_started(kept: Path | None, hearth: int | None) -> None:
    """Note which hearth this wick started, if any, or that it runs none now."""
    if kept is None:
        return
    if hearth is None:
        kept.unlink(missing_ok=True)
    else:
        kept.write_text(json.dumps({"hearth": hearth, "wick": os.getpid()}))


async def stop_left_behind(pid: int) -> None:
    """Stop a hearth a wick before this one left running, and wait until it has."""
    for sent in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, sent)
        for _ in range(100):
            if not alive(pid):
                return
            await asyncio.sleep(0.1)


@asynccontextmanager
async def running(data: Path, *, port: int, url: str, pages: str = "", kept: Path | None = None) -> AsyncIterator[Path]:
    """Have hearth running while this is, where it's kept (`data`): started here if it isn't already, and again if it
    stops. Give the socket it answers on. One running already is used as it is, but for one a wick before this left
    running, as one does that doesn't end by itself: that's stopped, and hearth started as it is now. `kept` is where
    wick notes which hearth it started, to know it again."""
    socket = data / "hearth.sock"
    if kept is not None and (behind := left_behind(kept, data)) is not None:
        log.warning("hearth %s outlived the wick that started it, on the code it started with: stopping it", behind)
        await stop_left_behind(behind)
    if await answers(socket):
        log.info("hearth runs already, started by someone else: wick uses it as it is")
        yield socket
        return

    process: asyncio.subprocess.Process | None = None

    async def start() -> None:
        nonlocal process
        process = started = await asyncio.create_subprocess_exec(
            program(),
            "--data",
            str(data),
            "serve",
            "--port",
            str(port),
            "--url",
            url,
            "--pages",
            pages,
            start_new_session=True,
        )
        note_started(kept, started.pid)
        for _ in range(300):
            if await answers(socket):
                return
            if started.returncode is not None:
                break
            await asyncio.sleep(0.1)
        if started.returncode is None:
            started.terminate()
        msg = "hearth didn't start: what it said is above"
        raise RuntimeError(msg)

    async def keep() -> None:
        wait = 1.0
        while True:
            assert process is not None
            await process.wait()
            log.error("hearth stopped by itself (%s); starting it again", process.returncode)
            await asyncio.sleep(wait)
            wait = min(wait * 2, 60)
            try:
                await start()
            except RuntimeError:
                log.exception("hearth didn't start again; trying in %.0f seconds", wait)

    keeping = None
    try:
        await start()
        keeping = asyncio.create_task(keep(), name="wick-keeps-hearth")
        yield socket
    finally:
        if keeping is not None:
            keeping.cancel()
            await asyncio.gather(keeping, return_exceptions=True)
        if process is not None and process.returncode is None:
            process.terminate()
            await process.wait()
        if process is not None:
            note_started(kept, None)


async def login_of_wick(data: Path, kept: Path) -> str:
    """wick's own login on hearth. Where it has none yet, whoever runs hearth invites it, as they would anyone."""
    if (known := kept_secret(kept)) is not None:
        return known
    invited = await asyncio.to_thread(
        subprocess.run,
        [program(), "--data", str(data), "invite", "wick", "--kind", "app", "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    code = json.loads(invited.stdout)["code"]
    async with (
        aiohttp.ClientSession(connector=aiohttp.UnixConnector(str(data / "hearth.sock"))) as session,
        session.post(f"http://hearth/in/{code}") as answer,
    ):
        login = (await answer.json())["login"]
    keep_secret(kept, login)
    return login


def kept_secret(path: Path) -> str | None:
    return path.read_text().strip() if path.exists() else None


def keep_secret(path: Path, secret: str) -> None:
    """Write what only whoever runs wick reads."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(f".{path.name}.new")
    fresh.unlink(missing_ok=True)
    with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        file.write(secret + "\n")
    fresh.replace(path)
