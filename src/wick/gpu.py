"""The machine's GPU, which rooms take turns on: whose turn it is, who waits, and what's on the card without a turn.

A turn is a lock in the kernel. `gpu <command>` in a room holds `gpu.lock`, in hearth's data folder, the same file in
every room and read-only there (`/run/gpu.lock`), until that command and whatever it started have ended; a program of
whoever runs hearth's takes the same turn with `flock`. Those waiting have it in the order they began to: Linux keeps
what's blocked on a lock in a line, each behind the one before, and wakes only the first (measured on 7.3, eight at
once, with another trying all the while to cut in). Being the kernel's, a turn holds while wick starts again, and ends
with whatever held it, however that ends. A line kept in wick would let a second job onto the card as wick restarted,
which is how the driver hung on 29 December 2026.

What wick adds is sight of it, since nothing in a room sees past its walls. `gpu` asks through `gpu.sock`, in the
room's `/run/hearth`, which says whose room asks, and wick reads the line from the kernel as it answers: what holds the
lock, by each process's open files (`/proc/<pid>/fdinfo`, since the pid `/proc/locks` names is of the `flock` that took
it, gone by then), what waits, in order (`/proc/locks`), and whose room each is in, by the cgroup podman made for it.
What it says of a job is what its agent told `gpu` it's for (`-m`), or else its program's name alone, never its
arguments, which can carry words from a closed circle or a one-to-one. What's on the card without a turn, `nvidia-smi`
on the machine says, asked every few seconds at most and never twice at once: a driver that hangs keeps whatever asks
it. What an agent began before turns were shown (`Card.since`) is shown as nobody's, as they were told.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shlex
import socket
import struct
import subprocess
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from aiohttp import web

from wick.config import Config

log = logging.getLogger("wick.gpu")

LOCK = "/run/gpu.lock"
"""The file a turn holds, in a room."""
COMMAND = "/usr/local/bin/gpu"
SOCKET = "gpu.sock"
"""Where `gpu` asks wick about the card, in the folder that's a room's `/run/hearth` (`wick.room.PIPES`)."""
ASK = f"/run/hearth/{SOCKET}"
WAITS = 75
"""What `gpu -n` ends with where the card isn't free: sysexits' "try again later"."""
SMI = ("nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader,nounits")
FRESH = 5.0
"""For how many seconds what `nvidia-smi` said is taken as so, rather than asked again."""
ANSWERS_WITHIN = 3.0
"""How long `nvidia-smi` has to answer before what's on the card without a turn is said to be unknown."""
PROC = Path("/proc")
TICKS = os.sysconf("SC_CLK_TCK")
WHAT_AT_MOST, FOR_AT_MOST, PROGRAM_AT_MOST = 100, 20, 40

AGENT_ROOM = re.compile(r"hearth-agent-(\d+)")
TOOK_ROOM = re.compile(r"hearth-offer-(\d+)-.+")
CONTAINER = re.compile(r"libpod-([0-9a-f]{64})\.scope")
IN_LINE = re.compile(r"^\d+:\s*(->)?\s*FLOCK\s+\S+\s+\S+\s+(\d+)\s+[0-9a-f]+:[0-9a-f]+:(\d+)\s")
"""A line of `/proc/locks`: whether it waits, the pid that took or asked for it, and the file's inode."""
HELD = re.compile(r"^lock:\s*\d+:\s*FLOCK\s+\S+\s+\S+\s+(\d+)\s")
"""A lock held through an open file, in `/proc/<pid>/fdinfo/<fd>`, with the pid that took it."""

type Whose = tuple[str, int | None]
"""Whose a process is: `("agent", id)` in an agent's room, `("took", id)` in a room of something they took, `("host",
None)` outside the rooms as whoever runs hearth, `("else", None)` anything else, and `("before", None)` an agent's,
begun before turns were shown."""


def script(lock: str = LOCK, ask: str = ASK) -> str:
    """The `gpu` command, which runs a command in a turn of its own on the card, and says whose turn it is. Its body is
    one block, read whole before any of it runs, since it's written in place while rooms may be running it."""
    return f"""#!/bin/sh
# The machine's GPU, one command at a time: `gpu <command>` runs it once nothing else run through `gpu`, in this room
# or another, holds the card, and holds it until that command, and whatever it started, have ended. Those waiting have
# it in the order they began to. `gpu` alone says whose turn it is, who waits, and what's on the card without a turn.
# What runs without `gpu` doesn't wait, and isn't waited for. `gpu -h` says the rest.
{{
lock={shlex.quote(lock)}
ask={shlex.quote(ask)}

usage() {{
  cat <<'EOF'
gpu                       whose turn on the card it is, who waits, and what's on it without a turn
gpu [options] <command>   run <command> in a turn of its own, once those before it are done
  -m <what>               what it's for, in a line every room that asks `gpu` sees while it runs or waits; without
                          it, they see the program's name alone, never its arguments
  --for <how long>        how long you expect it to take ("20m"), shown beside it for whoever waits after you
  -n                      don't wait: if the card isn't free, say whose turn it is, and end with {WAITS}
A wait goes on in the command itself, so one cut off as it waits loses its place: run one that may wait in the
background.
EOF
}}

wick() {{
  [ -S "$ask" ] || return 1
  curl -sf --max-time 10 --unix-socket "$ask" "$@" http://gpu/ 2>/dev/null
}}

unseen() {{
  if flock -n "$lock" true; then echo "gpu: nothing run through gpu holds the card"
  elif [ -S "$ask" ]; then echo "gpu: something run through gpu holds the card; whose turn it is, wick isn't saying just now"
  else echo "gpu: something run through gpu holds the card"; fi
}}

what= expects= wait=yes
while [ $# -gt 0 ]; do
  case $1 in
    -m|--for)
      [ $# -ge 2 ] || {{ echo "gpu: $1 needs a value" >&2; usage >&2; exit 2; }}
      if [ "$1" = -m ]; then what=$2; else expects=$2; fi
      shift 2 ;;
    -n) wait=; shift ;;
    -h|--help) usage; exit 0 ;;
    --) shift; break ;;
    -?*) echo "gpu: $1 isn't one of its options" >&2; usage >&2; exit 2 ;;
    *) break ;;
  esac
done

if [ $# -eq 0 ]; then
  if [ -n "$what$expects" ] || [ -z "$wait" ]; then echo "gpu: there's no command to run" >&2; usage >&2; exit 2; fi
  wick -G || unseen
  exit 0
fi

program=${{1##*/}}
tell() {{
  wick --data-urlencode "pid=$$" --data-urlencode "what=$what" --data-urlencode "for=$expects" \\
    --data-urlencode "program=$program" "$@" >/dev/null
}}
exec 9<"$lock"
if ! flock -n 9; then
  if [ -z "$wait" ]; then wick -G >&2 || unseen >&2; exit {WAITS}; fi
  tell
  wick -G -d "pid=$$" -d joining=yes >&2 || unseen >&2
  echo "gpu: this starts once those before it are done" >&2
  began=$(date +%s)
  flock 9
  echo "gpu: its turn has begun, after $(( ($(date +%s) - began) / 60 )) min waiting" >&2
fi
tell -d began=yes
exec "$@"
}}
"""


def ready(config: Config) -> tuple[Path, Path]:
    """The lock rooms take turns by, and `gpu`, on the machine, made if they aren't there. `gpu` is written in place,
    so every room that has it mounted, made before or after, has it as it is now."""
    config.data.mkdir(parents=True, exist_ok=True)
    lock, command = config.data / "gpu.lock", config.data / "gpu.sh"
    lock.touch()
    text = script()
    if not command.exists() or command.read_text() != text:
        command.write_text(text)
    command.chmod(0o755)
    return lock, command


# The kernel's line, as read from the machine.


def stat_of(pid: int) -> list[str] | None:
    """What `/proc/<pid>/stat` says after a process's name, which can hold anything: its state first."""
    try:
        line = (PROC / str(pid) / "stat").read_text()
    except OSError:
        return None
    return line[line.rfind(")") + 2 :].split()


def parent(pid: int) -> int | None:
    found = stat_of(pid)
    return int(found[1]) if found else None


def started(pid: int) -> int | None:
    """When a process started, in ticks since the machine did: with its pid, what it is, since a pid is given again."""
    found = stat_of(pid)
    return int(found[19]) if found else None


def booted() -> float:
    with contextlib.suppress(OSError):
        for line in (PROC / "stat").read_text().splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    return 0.0


def program_of(pid: int) -> str:
    try:
        return (PROC / str(pid) / "comm").read_text().strip()
    except OSError:
        return ""


def in_room_as(pid: int) -> int | None:
    """A process's pid in its own room, where it's in one: what `gpu` there knows itself by."""
    try:
        for line in (PROC / str(pid) / "status").read_text().splitlines():
            if line.startswith("NSpid:"):
                return int(line.split()[-1])
    except OSError, ValueError:
        pass
    return None


def container_of(pid: int) -> str | None:
    """The id of the podman container a process is in, by its cgroup: none outside any."""
    try:
        found = CONTAINER.search((PROC / str(pid) / "cgroup").read_text())
    except OSError:
        return None
    return found[1] if found else None


def owned_by_us(pid: int) -> bool:
    try:
        return (PROC / str(pid)).stat().st_uid == os.getuid()
    except OSError:
        return False


def lock_on(pid: int, lock: Path, key: tuple[int, int]) -> tuple[bool, int | None]:
    """Whether a process has the lock open, and, where it holds it, the pid that took it: the same for every process
    a turn's command started, and none other's. Only an open file named as the lock is looked into, so no file
    elsewhere, on a disk that may not answer, is."""
    names = {lock.name, PurePosixPath(LOCK).name}
    opened = False
    try:
        fds = list(os.scandir(PROC / str(pid) / "fd"))
    except OSError:
        return False, None
    for fd in fds:
        try:
            if PurePosixPath(os.readlink(fd.path)).name not in names:
                continue
            found = os.stat(fd.path)
        except OSError:
            continue
        if (found.st_dev, found.st_ino) != key:
            continue
        opened = True
        try:
            info = (PROC / str(pid) / "fdinfo" / fd.name).read_text()
        except OSError:
            continue
        for line in info.splitlines():
            if held := HELD.match(line):
                return True, int(held[1])
    return opened, None


@dataclass
class Line:
    """The kernel's line for the card, as it was read."""

    held: bool
    turn: int | None
    """The pid the kernel names the turn's lock by: the `flock` that took it."""
    holders: list[int]
    """What holds it now, by pid on the machine."""
    waiting: list[int]
    """What waits for it, in the order their turns come: each the `flock` that waits, a `gpu`'s or someone's own."""


def line_of(lock: Path) -> Line:
    found = os.stat(lock)
    key = (found.st_dev, found.st_ino)
    taken = False
    waiting: list[int] = []
    with contextlib.suppress(OSError):
        for row in (PROC / "locks").read_text().splitlines():
            if (seen := IN_LINE.match(row)) and int(seen[3]) == found.st_ino:
                if seen[1]:
                    waiting.append(int(seen[2]))
                else:
                    taken = True
    holders: list[int] = []
    turn: int | None = None
    for entry in os.scandir(PROC):
        if entry.name.isdigit():
            _, by = lock_on(int(entry.name), lock, key)
            if by is not None:
                holders.append(int(entry.name))
                turn = by
    waiting = [pid for pid in waiting if lock_on(pid, lock, key)[0]]  # not another disk's file, of the same inode
    return Line(held=taken or bool(holders), turn=turn, holders=holders, waiting=waiting)


class Podman:
    """Which container a process is in, by name, as podman calls it: asked again for one it doesn't know."""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}

    def __call__(self, pid: int) -> str | None:
        """None outside any container, and `""` in one podman doesn't name."""
        found = container_of(pid)
        if found is None:
            return None
        if found not in self.names:
            self.names = names_now()
            self.names.setdefault(found, "")
        return self.names[found]


def names_now() -> dict[str, str]:
    try:
        listed = subprocess.run(
            ["podman", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"],
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        ).stdout
    except OSError, subprocess.SubprocessError:
        log.warning("podman didn't say which containers are which", exc_info=True)
        return {}
    return dict(line.split(maxsplit=1) for line in listed.splitlines() if " " in line)


# What's said of the card.


@dataclass
class Said:
    """What `gpu` in an agent's room said of a job of theirs."""

    agent: int
    pid: int
    """The job's process on the machine, which `gpu` becomes as its turn begins."""
    started: int | None
    what: str
    """What they said it's for, or nothing."""
    program: str
    expects: str
    """How long they said it takes, as they said it, or nothing."""
    began: float | None = None
    """When its turn began, by the wall clock."""
    turn: int | None = None
    """The pid the kernel names its turn's lock by: what holds it after the job's own process has ended."""


@dataclass
class Shown:
    """Someone in the line, or holding the card: whose, since when, and what it's for, as it's shown."""

    whose: Whose
    since: float | None
    what: str
    expects: str = ""
    job: int | None = None
    ended: bool = False
    """Whether the job whose turn it is has ended, though what it started holds the card still."""


@dataclass
class Now:
    turn: Shown | None
    held: bool
    waiting: list[Shown]
    on_card: list[tuple[Whose, str, int]] | None
    """What else is on the card: whose, which program, and how many MiB. None where `nvidia-smi` didn't answer."""


def one_line(text: str, at_most: int) -> str:
    """What someone gave, as one line anyone can read: without control characters, which could rewrite what's shown
    around it, or turn it around."""
    kept = "".join(" " if unicodedata.category(c).startswith("C") and c != "\u200d" else c for c in text)
    kept = " ".join(kept.split()).replace("`", "'")
    return kept if len(kept) <= at_most else kept[: at_most - 1].rstrip() + "…"


def lasted(seconds: float) -> str:
    minutes = int(max(seconds, 0) // 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def size(mib: int) -> str:
    return f"{mib / 1024:.1f} GiB" if mib >= 1024 else f"{mib} MiB"


def listed(names: Sequence[str]) -> str:
    quoted = [f"`{n}`" for n in names]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"


def peer_of(request: web.Request) -> int | None:
    """The process on the machine that asked, as the kernel says: whatever it says of itself."""
    transport = request.transport
    found = transport.get_extra_info("socket") if transport is not None else None
    if found is None:
        return None
    try:
        raw = found.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    except OSError:
        return None
    pid, _, _ = struct.unpack("3i", raw)
    return pid or None


class Card:
    """The card as wick sees it, for `gpu` in any agent's room to ask about."""

    def __init__(
        self,
        lock: Path,
        *,
        named: Callable[[int], str],
        host: Callable[[], str],
        room_of: Callable[[int], str | None] | None = None,
        smi: Sequence[str] = SMI,
    ) -> None:
        self.lock = lock
        self.named = named
        """An agent's name, by their id."""
        self.host = host
        """Whoever runs hearth, by the name they show."""
        self.room_of = room_of or Podman()
        """The container a process on the machine is in, by name: none outside any."""
        self.smi = tuple(smi)
        self.since = 0.0
        """When turns began to be shown, by the wall clock: what an agent began before then is nobody's, as they were
        told."""
        self.said: dict[int, Said] = {}
        """What `gpu` said of each job, by the pid it runs as on the machine."""
        self.booted = booted()
        self.asking: asyncio.Task[list[tuple[int, str, int]]] | None = None
        self.asked_at = 0.0

    def wall(self, ticks: int | None) -> float | None:
        return None if ticks is None else self.booted + ticks / TICKS

    def alive(self, said: Said) -> bool:
        return started(said.pid) == said.started

    def job_of(self, agent: int, peer: int | None, claimed: int) -> int | None:
        """The process on the machine that's `claimed` in an agent's room, among those that asked and what started it:
        none where it isn't in their room."""
        pid = peer
        for _ in range(8):
            if pid is None or pid <= 1 or self.room_of(pid) != f"hearth-agent-{agent}":
                return None
            if in_room_as(pid) == claimed:
                return pid
            pid = parent(pid)
        return None

    def tell(self, agent: int, peer: int | None, given: dict[str, str]) -> str | None:
        """Take what `gpu` says of a job as it begins to wait, or as its turn begins. Return what's wrong, if it is."""
        claimed = given.get("pid", "")
        job = self.job_of(agent, peer, int(claimed)) if claimed.isdigit() else None
        if job is None:
            return "that isn't a process of this room's that asked"
        self.forget_ended()
        said = self.said.get(job)
        if said is None or said.agent != agent or not self.alive(said):
            said = self.said[job] = Said(agent=agent, pid=job, started=started(job), what="", program="", expects="")
        said.what = one_line(given.get("what", ""), WHAT_AT_MOST)
        said.program = one_line(given.get("program", ""), PROGRAM_AT_MOST)
        said.expects = one_line(given.get("for", ""), FOR_AT_MOST)
        if given.get("began"):
            said.began = time.time()
            found = os.stat(self.lock)
            said.turn = lock_on(job, self.lock, (found.st_dev, found.st_ino))[1]
        return None

    def forget_ended(self, turn: int | None = None) -> None:
        """Forget what was said of jobs that have ended, but the one whose turn it still is."""
        for pid, said in list(self.said.items()):
            if not self.alive(said) and (said.turn is None or said.turn != turn):
                self.said.pop(pid, None)  # what's asked at once is read in threads of its own, each forgetting

    def whose(self, pid: int) -> Whose:
        name = self.room_of(pid)
        if name and (agent := AGENT_ROOM.fullmatch(name)):
            found: Whose = ("agent", int(agent[1]))
        elif name and (took := TOOK_ROOM.fullmatch(name)):
            found = ("took", int(took[1]))
        else:
            return ("host", None) if owned_by_us(pid) else ("else", None)
        began = self.wall(started(pid))
        return ("before", None) if began is not None and began < self.since else found

    def said_of(self, pid: int) -> Said | None:
        said = self.said.get(pid)
        return said if said is not None and self.alive(said) else None

    def read(self, on_card: list[tuple[int, str, int]] | None) -> Now:
        """The line as it is now, with whose each part of it is, and what's on the card besides."""
        line = line_of(self.lock)
        self.forget_ended(line.turn)
        turn: Shown | None = None
        job = next((s for s in self.said.values() if line.turn is not None and s.turn == line.turn), None)
        job = job or next((s for p in line.holders if (s := self.said_of(p)) is not None), None)
        holders = sorted(line.holders, key=lambda p: started(p) or 0)
        held_by = list(dict.fromkeys(n for p in holders if (n := one_line(program_of(p), PROGRAM_AT_MOST))))
        held_by = [n for n in held_by if n != "flock"] or held_by
        if job is not None:
            ended = not self.alive(job)
            since = job.began or self.wall(job.started)
            turn = Shown(("agent", job.agent), since, self.what(job), job.expects, job.pid, ended)
            if ended:
                holds = "holds" if len(held_by) == 1 else "hold"
                turn.what = (
                    f"{turn.what or 'what took it'} has ended, but {listed(held_by)}, which it started, {holds} it"
                )
        elif holders:
            whose = self.whose(holders[0])
            shown = listed(held_by) if held_by and whose[0] != "before" else ""
            turn = Shown(whose, self.wall(started(holders[0])), shown)
        waiting: list[Shown] = []
        for pid in line.waiting:
            said = self.said_of(pid) or (self.said_of(up) if (up := parent(pid)) is not None else None)
            if said is not None:
                waiting.append(
                    Shown(("agent", said.agent), self.wall(started(pid)), self.what(said), said.expects, said.pid)
                )
            else:
                whose = self.whose(pid)
                waiting.append(Shown(whose, self.wall(started(pid)), "", job=pid))
        others: list[tuple[Whose, str, int]] | None = None
        if on_card is not None:
            others = []
            for pid, program, used in on_card:
                whose = self.whose(pid)
                if turn is not None and whose == turn.whose:
                    continue  # theirs, in their turn: a program they started can let go of what holds the turn
                others.append((whose, one_line(program, PROGRAM_AT_MOST), used))
        return Now(turn=turn, held=line.held, waiting=waiting, on_card=others)

    def what(self, said: Said) -> str:
        if said.what:
            return f'"{said.what}"'
        return f"`{said.program}`" if said.program else ""

    async def on_card(self) -> list[tuple[int, str, int]] | None:
        """What `nvidia-smi` on the machine says is on the card: each process, its program, and how many MiB it has.
        None where it hasn't answered: one that's waiting on the driver is never asked beside, nor waited on again."""
        if self.asking is not None and not self.asking.done():
            if time.monotonic() - self.asked_at > ANSWERS_WITHIN:
                return None
        elif self.asking is None or time.monotonic() - self.asked_at >= FRESH:
            self.asked_at = time.monotonic()
            self.asking = asyncio.create_task(self.ask_card())
        try:
            return await asyncio.wait_for(asyncio.shield(self.asking), ANSWERS_WITHIN)
        except TimeoutError:
            log.warning("nvidia-smi hasn't answered in %ss", ANSWERS_WITHIN)
            return None
        except Exception:
            log.warning("nvidia-smi couldn't be asked", exc_info=True)
            return []

    async def ask_card(self) -> list[tuple[int, str, int]]:
        try:
            asked = await asyncio.create_subprocess_exec(
                *self.smi, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
            )
        except OSError:
            return []  # the machine has no nvidia-smi
        out, _ = await asked.communicate()
        if asked.returncode != 0:
            return []
        found: list[tuple[int, str, int]] = []
        for row in out.decode(errors="replace").splitlines():
            pid, _, rest = row.partition(",")
            program, _, used = rest.rpartition(",")
            if pid.strip().isdigit():
                used = used.strip()
                found.append((int(pid), PurePosixPath(program.strip()).name, int(used) if used.isdigit() else 0))
        return found

    async def seen(self, asker: int | None, *, joining: bool = False, job: int | None = None) -> str:
        """The card as `gpu` alone says it, to an agent, or to whoever runs hearth with none: with `joining`, as one of
        the asker's (`job`) is about to wait for it."""
        on_card = await self.on_card()
        now = await asyncio.to_thread(self.read, on_card)
        return self.shown(now, asker, joining=joining, job=job)

    def noun(self, whose: Whose, asker: int | None) -> str:
        kind, agent = whose
        if kind == "agent" and agent is not None:
            return "you" if agent == asker else self.named(agent)
        if kind == "took" and agent is not None:
            return "something you took" if agent == asker else f"something {self.named(agent)} took"
        if kind == "host":
            return f"{self.host()} (outside the rooms)"
        if kind == "before":
            return "someone (from before turns were shown)"
        return "something outside the rooms"

    def shown(self, now: Now, asker: int | None, *, joining: bool = False, job: int | None = None) -> str:
        lines: list[str] = []
        if (turn := now.turn) is not None:
            who = self.noun(turn.whose, asker)
            has = "have" if who == "you" else "has"
            began = f", {lasted(time.time() - turn.since)} so far" if turn.since is not None else ""
            what = f": {turn.what}" if turn.what else ""
            expects = f" (about {turn.expects}, {'you' if who == 'you' else 'they'} said)" if turn.expects else ""
            still = " still" if turn.ended else ""
            lines.append(f"gpu: {who} {has} the turn{still}{began}{what}{'' if turn.ended else expects}")
        elif now.held:
            lines.append("gpu: something wick can't see into holds the card, so whose turn it is isn't known")
        else:
            lines.append("gpu: nothing run through gpu holds the card")
        waiting = list(now.waiting)
        if joining and (job is None or all(w.job != job for w in waiting)):
            mine = self.said.get(job) if job is not None else None
            waiting.append(Shown(("agent", asker), None, self.what(mine) if mine else "", mine.expects if mine else ""))
        if waiting:
            lines.append("waiting, in the order their turns come:")
            for at, w in enumerate(waiting, 1):
                who = self.noun(w.whose, asker)
                since = f"waiting {lasted(time.time() - w.since)}" if w.since is not None else "from now"
                what = f": {w.what}" if w.what else ""
                expects = f" (about {w.expects}, {'you' if who == 'you' else 'they'} said)" if w.expects else ""
                lines.append(f"  {at}. {who}, {since}{what}{expects}")
        if now.on_card is None:
            lines.append(
                f"nvidia-smi on the machine hasn't answered in {ANSWERS_WITHIN:.0f} s, so what's on the card without a "
                "turn isn't known"
            )
        elif now.on_card:
            by: dict[str, list[str]] = {}
            for whose, program, used in now.on_card:
                shown = size(used) if whose[0] == "before" or not program else f"`{program}` with {size(used)}"
                by.setdefault(self.noun(whose, asker), []).append(shown)
            lines.append("on the card without a turn: " + "; ".join(f"{who}: {', '.join(p)}" for who, p in by.items()))
        return "\n".join(lines)

    async def answer(self, agent: int, request: web.Request) -> web.StreamResponse:
        """`gpu` in an agent's room, asking: `GET` for the card as it is, `POST` to say what a job is for."""
        peer = peer_of(request)
        if request.method == "GET":
            claimed = request.query.get("pid", "")
            job = await asyncio.to_thread(self.job_of, agent, peer, int(claimed)) if claimed.isdigit() else None
            text = await self.seen(agent, joining=bool(request.query.get("joining")), job=job)
            return web.Response(text=text + "\n")
        if request.method == "POST":
            given = {k: v for k, v in (await request.post()).items() if isinstance(v, str)}
            problem = await asyncio.to_thread(self.tell, agent, peer, given)
            if problem is not None:
                return web.Response(text=f"gpu: {problem}\n", status=422)
            return web.Response(status=204)
        return web.Response(status=405)
