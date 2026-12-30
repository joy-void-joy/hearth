"""Turns on the GPU, as rooms see them: whose turn it is, who waits and in what order, what's on the card without a
turn, and what's said of each, as `gpu` in a room says it. With real locks, real `gpu` scripts and real processes, each
given a room by what's in its environment, and a made-up `nvidia-smi`."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import shutil
import signal
import subprocess
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
import pytest_asyncio
from aiohttp import web
from test_hub import spawn
from test_hub import hub  # noqa: F401 - a fixture

from wick import gpu, room
from wick.agent import Runner
from wick.config import Config
from wick.door import Door
from wick.gpu import Card, line_of, one_line
from wick.hub import GPU_SHOWN, Hub

pytestmark = pytest.mark.skipif(
    shutil.which("flock") is None or shutil.which("curl") is None, reason="needs flock and curl, as rooms have them"
)

NAMES = {7: "Ada", 8: "Oak"}
ROOMED = "TEST_ROOM"
"""What says which room a process here stands for: rooms are found by their cgroup, and these are in none."""


def room_by_env(pid: int) -> str | None:
    try:
        env = (Path("/proc") / str(pid) / "environ").read_bytes().split(b"\0")
    except OSError:
        return None
    return next((e.split(b"=", 1)[1].decode() for e in env if e.startswith(f"{ROOMED}=".encode())), None)


def in_room(agent: int | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != ROOMED}
    return env if agent is None else {**env, ROOMED: f"hearth-agent-{agent}"}


async def until(check: Callable[[], bool], within: float = 10.0) -> None:
    deadline = time.monotonic() + within
    while not check():
        assert time.monotonic() < deadline, "it never came about"
        await asyncio.sleep(0.02)


@dataclasses.dataclass
class Machine:
    """A card, and a room's `gpu` for each agent, asking it through a door of theirs."""

    folder: Path
    lock: Path
    card: Card

    async def gpu(self, agent: int, *args: str, quiet: bool = False) -> asyncio.subprocess.Process:
        out = subprocess.DEVNULL if quiet else subprocess.PIPE
        return await asyncio.create_subprocess_exec(
            "sh", str(self.folder / f"gpu{agent}"), *args, env=in_room(agent), stdout=out, stderr=out
        )

    async def says(self, agent: int, *args: str) -> str:
        asked = await self.gpu(agent, *args)
        out, err = await asked.communicate()
        return (out + err).decode()

    def line(self) -> gpu.Line:
        return line_of(self.lock)


@pytest_asyncio.fixture
async def machine(tmp_path: Path) -> AsyncIterator[Machine]:
    lock = tmp_path / "gpu.lock"
    lock.touch()
    card = Card(lock, named=NAMES.__getitem__, host=lambda: "Lou", room_of=room_by_env, smi=("false",))
    doors: list[Door] = []
    for agent in NAMES:

        async def answer(request: web.Request, agent: int = agent) -> web.StreamResponse:
            return await card.answer(agent, request)

        door = Door(tmp_path / "no-hearth.sock", tmp_path / str(agent), lambda: "", card=answer)
        await door.open()
        doors.append(door)
        (tmp_path / f"gpu{agent}").write_text(gpu.script(str(lock), str(tmp_path / str(agent) / gpu.SOCKET)))
    made = Machine(tmp_path, lock, card)
    try:
        yield made
    finally:
        for door in doors:
            await door.close()
        for pid in line_of(lock).holders + line_of(lock).waiting:
            os.kill(pid, signal.SIGKILL)


async def test_gpu_says_whose_turn_it_is_and_who_waits_in_the_order_they_have_it(machine: Machine) -> None:
    order = machine.folder / "zinnia"
    ada = await machine.gpu(7, "-m", "solstice video", "--for", "20m", "sleep", "30")
    await until(lambda: any(s.began for s in machine.card.said.values()))
    oak = await machine.gpu(8, "sh", "-c", f"echo oak >> {order}")
    await until(lambda: len(machine.line().waiting) == 1)
    lou = await asyncio.create_subprocess_exec(
        "flock", str(machine.lock), "sh", "-c", f"echo lou >> {order}", env=in_room(None)
    )
    await until(lambda: len(machine.line().waiting) == 2)

    told = await machine.says(8)
    assert told.splitlines() == [
        'gpu: Ada has the turn, under a minute so far: "solstice video" (about 20m, they said)',
        "waiting, in the order their turns come:",
        "  1. you, waiting under a minute: `sh`",
        "  2. Lou (outside the rooms), waiting under a minute",
    ]
    assert "zinnia" not in told, "a command's arguments are never shown"
    assert (await machine.says(7)).startswith('gpu: you have the turn, under a minute so far: "solstice video"')

    again = await machine.gpu(7, "-m", "and then this", "sh", "-c", f"echo ada >> {order}")
    await until(lambda: len(machine.line().waiting) == 3)
    assert "  2. Lou (outside the rooms)" in await machine.says(7)
    ada.terminate()
    _, waited = await again.communicate()
    assert '  3. you, from now: "and then this"' in waited.decode()
    assert "this starts once those before it are done" in waited.decode()
    assert "its turn has begun, after 0 min waiting" in waited.decode()
    await asyncio.gather(oak.wait(), lou.wait(), ada.wait())
    assert order.read_text().split() == ["oak", "lou", "ada"]
    assert (await machine.says(8)).strip() == "gpu: nothing run through gpu holds the card"
    assert machine.card.said == {}, "what was said of a job goes as it does"


async def test_gpu_n_says_whose_turn_it_is_rather_than_waiting(machine: Machine) -> None:
    await machine.gpu(7, "sleep", "30", quiet=True)
    await until(lambda: any(s.began for s in machine.card.said.values()))
    asked = await machine.gpu(8, "-n", "true")
    _, err = await asked.communicate()
    assert asked.returncode == gpu.WAITS
    assert err.decode().startswith("gpu: Ada has the turn, under a minute so far: `sleep`")
    assert machine.line().waiting == []


async def test_a_turn_held_by_what_a_job_left_running_says_so(machine: Machine) -> None:
    job = await machine.gpu(7, "-m", "a server", "sh", "-c", "sleep 30 & exit 0", quiet=True)
    await job.wait()
    await until(lambda: bool(machine.line().holders))
    assert (await machine.says(8)).splitlines()[0] == (
        'gpu: Ada has the turn still, under a minute so far: "a server" has ended, but `sleep`, which it started, '
        "holds it"
    )


async def test_what_began_before_turns_were_shown_is_nobodys(machine: Machine) -> None:
    await asyncio.create_subprocess_exec("flock", str(machine.lock), "sleep", "30", env=in_room(7))
    await until(lambda: bool(machine.line().holders))
    machine.card.since = time.time() + 60
    before = await machine.says(8)
    assert before.startswith("gpu: someone (from before turns were shown) has the turn, under a minute so far\n")
    assert "Ada" not in before and "sleep" not in before
    machine.card.since = 0
    assert (await machine.says(8)).startswith("gpu: Ada has the turn, under a minute so far: `sleep`")


async def test_only_a_rooms_own_process_says_what_a_job_is_for(machine: Machine) -> None:
    oaks = await asyncio.create_subprocess_exec("sleep", "30", env=in_room(8))
    try:
        for peer, claimed in ((oaks.pid, oaks.pid), (os.getpid(), os.getpid())):
            assert machine.card.tell(7, peer, {"pid": str(claimed), "what": "mine now"}) is not None
        assert machine.card.tell(8, oaks.pid, {"pid": str(oaks.pid), "what": "mine"}) is None
        assert machine.card.said[oaks.pid].what == "mine"
    finally:
        oaks.kill()
        await oaks.wait()


def test_what_someone_says_of_a_job_is_one_line_anyone_can_read() -> None:
    said = one_line("\x1b[31mred\x1b[0m\nand then\u202e`rm -rf`" + "x" * 200, gpu.WHAT_AT_MOST)
    assert not any(c in said for c in "\x1b\n\u202e`") and len(said) == gpu.WHAT_AT_MOST and said.endswith("…")
    assert one_line("👩\u200d🔬 lab", 20) == "👩\u200d🔬 lab"


async def test_whats_on_the_card_without_a_turn_is_shown_by_whose_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "gpu.lock"
    lock.touch()
    oaks = await asyncio.create_subprocess_exec("sleep", "30", env=in_room(8))
    smi, asked = tmp_path / "smi", tmp_path / "asked"
    smi.write_text(
        f"#!/bin/sh\necho $$ >> {asked}\n"
        f"echo '{oaks.pid}, /home/agent/work/blender/blender, 5120'\necho '{os.getpid()}, python3, 300'\n"
    )
    smi.chmod(0o755)
    card = Card(lock, named=NAMES.__getitem__, host=lambda: "Lou", room_of=room_by_env, smi=(str(smi),))
    try:
        told = await card.seen(7)
        assert told.splitlines()[-1] == (
            "on the card without a turn: Oak: `blender` with 5.0 GiB; Lou (outside the rooms): `python3` with 300 MiB"
        )
        await card.seen(8)
        assert len(asked.read_text().split()) == 1, "asked again only every few seconds"

        hung = tmp_path / "hung"
        hung.write_text(f"#!/bin/sh\necho $$ >> {asked}\nexec sleep 30\n")
        hung.chmod(0o755)
        monkeypatch.setattr("wick.gpu.ANSWERS_WITHIN", 0.2)
        card = Card(lock, named=NAMES.__getitem__, host=lambda: "Lou", room_of=room_by_env, smi=(str(hung),))
        assert "nvidia-smi on the machine hasn't answered" in await card.seen(7)
        began = time.monotonic()
        assert "hasn't answered" in await card.seen(8)
        assert time.monotonic() - began < 0.2, "what's waiting on the driver isn't waited on again"
        assert len(asked.read_text().split()) == 2, "nor asked beside"
    finally:
        oaks.kill()
        await oaks.wait()
        os.kill(int(asked.read_text().split()[-1]), signal.SIGKILL)
        if card.asking is not None:
            await card.asking


def test_gpu_is_written_in_place_for_rooms_already_made(tmp_path: Path) -> None:
    config = Config(data=tmp_path / "data", gpu=True)
    lock, command = gpu.ready(config)
    made = command.stat().st_ino
    command.write_text("#!/bin/sh\necho as it was\n")
    gpu.ready(config)
    assert command.stat().st_ino == made and command.read_text() == gpu.script()
    assert lock.exists() and f"{room.PIPES}/{gpu.SOCKET}" == gpu.ASK


async def test_whoever_was_here_before_gpu_said_whose_turn_it_is_is_told_once(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    hub.config = dataclasses.replace(hub.config, gpu=True)
    hub.card = Card(hub.config.data / "gpu.lock", named=hub.name_of, host=hub.host_name)
    hub.store.db.execute("delete from marks where name = ?", (GPU_SHOWN,))  # as if they'd been here before
    await hub.settle_in()
    await hub.settle_in()
    (told,) = [i for i in hub.store.unread(ada) if "How rooms take turns on the GPU changed" in i.text]
    assert told.kind == "notice" and not told.wakes and "never its arguments" in told.text
    assert hub.card.since == hub.store.mark(GPU_SHOWN) and hub.card.since > 0
    assert Runner(hub, ada).door.card is not None, "their room can ask"
    kit = await spawn(hub, name="kit")
    assert not [i for i in hub.store.unread(kit) if "How rooms take turns" in i.text]  # the guide has it


async def test_nobody_is_told_of_turns_shown_where_rooms_have_no_gpu(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    hub.store.db.execute("delete from marks where name = ?", (GPU_SHOWN,))
    await hub.settle_in()
    assert not [i for i in hub.store.unread(ada) if "How rooms take turns" in i.text]
    assert hub.store.mark(GPU_SHOWN) is not None and hub.card is None
    assert Runner(hub, ada).door.card is None
