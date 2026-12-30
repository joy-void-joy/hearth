"""When something gets stuck: a GPU whose driver hangs, a room that can't stop, a session that fails, and rooms that
give way to whoever runs hearth. Found on 29 December 2026, as three rooms on one card left it stuck until the machine
restarted, and an agent's session failed on a picture, then couldn't start in a room left stopping."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import CLIJSONDecodeError, ProcessError
from test_hub import posted, runner, spawn
from test_hub import hub  # noqa: F401 - a fixture

from wick import room
from wick.agent import LONGEST, why_failed
from wick.config import Config
from wick.gpu import script as gpu_script
from wick.guide import guide
from wick.hub import Hub

# A room that can't be stopped.


def test_what_is_held_in_the_kernel_is_found_by_name(tmp_path: Path) -> None:
    for pid, line in {"1": "1 (blender) D 0 1", "2": "2 (my (odd) name) S 0 1", "3": "3 (x) y) D 0 1"}.items():
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "stat").write_text(line)
    assert room.in_kernel(["1", "2", "3", "4"], tmp_path) == {"1": "blender", "3": "x) y"}


def test_a_room_with_something_held_in_it_isnt_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr("subprocess.run", lambda args, **k: ran.append(args) or subprocess.CompletedProcess(args, 0))
    monkeypatch.setattr("wick.room.held_in", lambda name: ["blender"])
    assert room.stop(7) == ["blender"] and ran == [], "podman would leave it stopping"
    monkeypatch.setattr("wick.room.held_in", lambda name: [])
    assert room.stop(7) == [] and [args[:2] for args in ran] == [["podman", "stop"]]


async def test_a_room_with_something_held_in_it_stays_awake_until_it_can_sleep(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada = runner(hub, await spawn(hub, name="ada"))
    held = ["blender"]
    stopped: list[int] = []

    def stop(agent_id: int) -> list[str]:
        if not held:
            stopped.append(agent_id)
        return list(held)

    monkeypatch.setattr("wick.room.stop", stop)
    monkeypatch.setattr("wick.room.serving", lambda agent_id: False)
    await ada.disconnect()
    assert ada.resting and ada.held == ["blender"] and stopped == []
    await ada.let_sleep()
    assert ada.resting, "tried again, and still held"
    held.clear()
    await ada.let_sleep()
    assert not ada.resting and ada.held == [] and stopped == [ada.id]


# A session that fails.


async def failing(hub: Hub, agent_id: int, error: Exception, monkeypatch: pytest.MonkeyPatch) -> list[str]:  # noqa: F811
    """Have an agent's session fail with `error` as it next takes something in, and return the notes said of it."""
    ada = runner(hub, agent_id)

    async def turn(items: Any) -> None:
        raise error

    monkeypatch.setattr(ada, "turn", turn)
    monkeypatch.setattr("wick.room.stop", lambda agent_id: [])
    monkeypatch.setattr("wick.room.serving", lambda agent_id: False)
    await ada.run()
    return [text for who, _, text in posted(hub) if who == "hearth" and "went wrong" in text]


async def test_a_failed_session_says_why_once_for_each_reason(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada", message="hello")
    stuck = room.not_awake(hub.config, ada)
    stuck.parent.mkdir(parents=True, exist_ok=True)
    first = await failing(hub, ada, CLIJSONDecodeError("{", ValueError("too long")), monkeypatch)
    assert len(first) == 1 and "longer than wick reads" in first[0]
    stuck.write_text("their room is stuck stopping\n")
    then = await failing(hub, ada, ProcessError("exit 1", exit_code=1), monkeypatch)
    assert len(then) == 2 and "**ada**'s session: their room is stuck stopping." in then[1]
    again = await failing(hub, ada, ProcessError("exit 1", exit_code=1), monkeypatch)
    assert len(again) == 2, "the same reason isn't said twice"


async def test_a_room_stays_awake_a_while_after_its_session_fails(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada = await spawn(hub, name="ada", message="hello")
    stopped: list[int] = []
    await failing(hub, ada, RuntimeError("it broke"), monkeypatch)
    monkeypatch.setattr("wick.room.stop", lambda agent_id: stopped.append(agent_id) or [])
    them = runner(hub, ada)
    await them.let_sleep()
    assert them.resting and stopped == [], "what they left running goes on"
    them.awake_until = time.monotonic() - 1
    await them.let_sleep()
    assert not them.resting and stopped == [ada]


def test_only_what_wick_can_tell_is_said() -> None:
    assert why_failed(RuntimeError("anything at all"), None) is None
    assert why_failed(RuntimeError("x"), "their room didn't start") == "their room didn't start"


async def test_a_picture_in_one_message_doesnt_end_a_session(hub: Hub) -> None:  # noqa: F811
    options = runner(hub, await spawn(hub, name="ada")).options()
    assert options.max_buffer_size == LONGEST >= 64 * 2**20


def made_up_podman(tmp_path: Path, *, starts: bool, state: str) -> dict[str, str]:
    """An environment with a podman that starts a room or doesn't, and says its state is `state`."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    fake = bin_ / "podman"
    fake.write_text(
        f'#!/bin/sh\ncase "$1" in start) exit {0 if starts else 1};; inspect) echo {state};; esac\nexit 0\n'
    )
    fake.chmod(0o755)
    return {"PATH": f"{bin_}:/usr/bin:/bin"}


def wake_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Config, Path]:
    config = Config(data=tmp_path / "data")
    for name in ("prepare_home", "ensure_claude", "ensure_pool", "by_itself", "lend_into", "ensure_room"):
        monkeypatch.setattr(f"wick.room.{name}", lambda *a, **k: tmp_path)
    monkeypatch.setattr("wick.room.claude_in", lambda *a, **k: "true")
    (config.agents / "7").mkdir(parents=True)
    room.prepare(config, 7, "ada")
    return config, room.waking(config, 7)


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ("stopping", "their room is stuck stopping, since something in it can't be killed"),
        ("exited", "their room didn't start"),
    ],
)
def test_a_room_that_stays_asleep_says_why_where_wick_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str, said: str
) -> None:
    config, script = wake_script(tmp_path, monkeypatch)
    env = made_up_podman(tmp_path, starts=False, state=state)
    done = subprocess.run(["sh", str(script)], capture_output=True, text=True, env=env, check=False)
    assert done.returncode == 1 and f"hearth: {said}" in done.stderr
    assert said in (room.why_not_awake(config, 7) or "")
    awake = made_up_podman(tmp_path, starts=True, state="running")
    woke = subprocess.run(["sh", str(script)], capture_output=True, text=True, env=awake, check=False)
    assert woke.returncode == 0, woke.stderr
    assert room.why_not_awake(config, 7) is None, "what it said before is gone once it wakes"


# Rooms that give way, and take turns on the GPU.


def made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: Config) -> list[str]:
    """The `podman create` that makes a new room for agent 7, as `config` has it."""
    ran: list[list[str]] = []
    monkeypatch.setattr("wick.room.run", lambda *args, **k: ran.append(list(args)) or "")
    monkeypatch.setattr("wick.room.volume_path", lambda *a: tmp_path)
    monkeypatch.setattr("subprocess.run", lambda *a, **k: subprocess.CompletedProcess(a, 1))
    room.ensure_room(config, 7, tmp_path / "home", "claude", "hearth")
    return next(args for args in ran if args[:2] == ["podman", "create"])


def test_rooms_in_the_pool_give_way_and_have_the_gpus_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = Config(data=tmp_path / "data", pool="40g", memory="24g", gpu=True)
    args = made(tmp_path, monkeypatch, config)
    assert {"--cgroup-parent=hearth.slice", "--oom-score-adj=500", "--memory=24g"} <= set(args)
    assert f"{config.data / 'gpu.lock'}:/run/gpu.lock:ro" in args
    assert f"{config.data / 'gpu.sh'}:/usr/local/bin/gpu:ro" in args
    alone = made(tmp_path, monkeypatch, Config(data=tmp_path / "data"))
    assert not any(a.startswith(("--cgroup-parent", "--oom-score-adj")) or "gpu" in a for a in alone)


def test_the_pool_is_limited_as_systemd_takes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr("wick.room.run", lambda *args, **k: ran.append(args) or "")
    room.ensure_pool(Config(pool="40g"))
    room.ensure_pool(Config())
    assert ran == [
        ("systemctl", "--user", "set-property", "--runtime", "hearth.slice", "MemoryMax=40G", "CPUWeight=20")
    ]


@pytest.mark.parametrize(
    ("found", "config", "again"),
    [
        ("running|user.slice|/home/agent ", Config(), True),  # it can't reach hearth, so it's made again however it is
        ("running|user.slice|/run/hearth ", Config(pool="40g"), False),  # awake: nothing of theirs stops for it
        ("exited|user.slice|/run/hearth ", Config(pool="40g"), True),
        ("exited|hearth.slice|/run/hearth ", Config(pool="40g"), False),
        ("exited|hearth.slice|/run/hearth ", Config(pool="40g", gpu=True), True),
        ("exited|hearth.slice|/run/hearth /run/gpu.lock ", Config(pool="40g", gpu=True), False),
        ("exited|user.slice|/run/hearth ", Config(), False),
    ],
)
def test_a_room_is_made_again_for_what_it_lacks_once_it_sleeps(
    monkeypatch: pytest.MonkeyPatch, found: str, config: Config, again: bool
) -> None:
    ran: list[str] = []
    monkeypatch.setattr(
        "wick.room.run", lambda *args, **k: found if args[1] == "inspect" else ran.append(args[1]) or ""
    )
    monkeypatch.setattr("wick.room.stop", lambda agent_id: [])
    assert (room.made_again(7, config) is not None) == again
    assert ran == (["commit", "rm"] if again else [])


def test_a_room_with_something_held_in_it_is_made_again_later(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("wick.room.run", lambda *args, **k: "exited|user.slice|/run/hearth ")
    monkeypatch.setattr("wick.room.stop", lambda agent_id: ["blender"])
    assert room.made_again(7, Config(pool="40g")) is None


@pytest.mark.skipif(shutil.which("flock") is None, reason="needs flock, as rooms have it")
def test_gpu_runs_one_command_at_a_time(tmp_path: Path) -> None:
    lock = tmp_path / "gpu.lock"
    lock.touch()
    gpu = tmp_path / "gpu"
    gpu.write_text(gpu_script(str(lock), str(tmp_path / "nobody-answers.sock")))  # turns are taken without wick
    assert "nothing" in subprocess.run(["sh", str(gpu)], capture_output=True, text=True, check=True).stdout
    first = subprocess.Popen(["sh", str(gpu), "sleep", "1.5"])
    try:
        deadline = time.monotonic() + 5
        while subprocess.run(["flock", "-n", str(lock), "true"], check=False).returncode == 0:
            assert time.monotonic() < deadline, "the first never held it"
            time.sleep(0.02)
        assert "something" in subprocess.run(["sh", str(gpu)], capture_output=True, text=True, check=True).stdout
        began = time.monotonic()
        second = subprocess.run(["sh", str(gpu), "true"], capture_output=True, text=True, check=True)
        assert time.monotonic() - began > 0.5 and "starts once those before it are done" in second.stderr
    finally:
        first.wait()


def test_the_guide_says_how_rooms_take_turns_on_the_gpu() -> None:
    told = guide(warn_at=1, last_warning_at=1, gpu=True)
    assert "`gpu <command>`" in told and "29 December 2026" in told
    assert "gpu <command>" not in guide(warn_at=1, last_warning_at=1)
