"""What wick needs of the machine: podman and git, and nothing it can run in a room instead. Rooms' walls are set from a
room beside each, which shares its network alone; Claude Code and Codex, where the machine has neither, are installed in
a room, and taken from there as the machine's own would be. With a made-up podman where what counts is what podman is
asked, and a real room where it's the walls."""

from __future__ import annotations

import json
import shlex
import socket
import subprocess
import time
from itertools import count
from pathlib import Path

import pytest
from test_hub import in_podman

from wick import room
from wick.config import Config

ids = count(1)


def made_up_podman(tmp_path: Path, *, walls: bool = True) -> dict[str, str]:
    """An environment with a podman that keeps what it's asked, and what it's given to set walls, which it sets unless
    told not to."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    fake = bin_ / "podman"
    fake.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >>{tmp_path}/asked\n'
        f'case "$1" in run) cat >{tmp_path}/given; exit {0 if walls else 1};; inspect) echo running;; esac\n'
        "exit 0\n"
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


def test_a_rooms_walls_are_set_from_a_room_beside_it_that_may_change_its_network_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, script = wake_script(tmp_path, monkeypatch)
    done = subprocess.run(
        ["sh", str(script)], capture_output=True, text=True, env=made_up_podman(tmp_path), check=False
    )
    assert done.returncode == 0, done.stderr
    asked = (tmp_path / "asked").read_text().splitlines()
    walls = [line.split() for line in asked if line.startswith("run ")]
    assert walls == [room.walls("hearth-agent-7")[1:]]
    assert "--network=container:hearth-agent-7" in walls[0]
    assert {"--cap-drop=all", "--cap-add=NET_ADMIN", "--security-opt=no-new-privileges"} <= set(walls[0])
    assert not any(arg.startswith(("-v", "--volume", "--mount", "--pid", "--privileged")) for arg in walls[0])
    assert (tmp_path / "given").read_text() == room.WALLS.read_text()
    assert asked.index(shlex.join(walls[0])) < next(i for i, line in enumerate(asked) if line.startswith("exec "))
    assert "nsenter" not in script.read_text() and "unshare" not in script.read_text()


def test_a_room_whose_walls_cant_be_set_is_put_back_to_sleep_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, script = wake_script(tmp_path, monkeypatch)
    env = made_up_podman(tmp_path, walls=False)
    done = subprocess.run(["sh", str(script)], capture_output=True, text=True, env=env, check=False)
    assert done.returncode == 1
    assert "their room's walls couldn't be set" in (room.why_not_awake(config, 7) or "")
    asked = (tmp_path / "asked").read_text().splitlines()
    assert "stop -t 1 hearth-agent-7" in asked
    assert not any(line.startswith("exec ") for line in asked)


@pytest.mark.parametrize(
    ("on_the_machine", "missing"),
    [({"podman", "git"}, None), ({"git"}, "podman"), ({"podman"}, "git")],
)
def test_wick_needs_podman_and_git_of_the_machine_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch, on_the_machine: set[str], missing: str | None
) -> None:
    monkeypatch.setattr("wick.room.shutil.which", lambda name: f"/usr/bin/{name}" if name in on_the_machine else None)
    if missing is None:
        room.ensure_tools()
        return
    with pytest.raises(SystemExit, match=f"needs {missing} on this machine"):
        room.ensure_tools()


class Installing:
    """A stand-in for running a command, which installs as podman would have the room do, into the folder it's given
    as `/out`: what `does` makes there."""

    def __init__(self, does: dict[str, object]) -> None:
        self.does = does
        self.asked: list[tuple[str, ...]] = []

    def __call__(self, *args: str, cwd: Path | None = None, given: str | None = None) -> str:
        self.asked.append(args)
        out = Path(next(arg for arg in args if arg.endswith(":/out:rw")).removesuffix(":/out:rw"))
        for path, what in self.does.items():
            (out / path).parent.mkdir(parents=True, exist_ok=True)
            (out / path).write_text(what if isinstance(what, str) else json.dumps(what))
            (out / path).chmod(0o755)
        return "2.1.0 (Claude Code)\n"


def test_without_claude_code_on_the_machine_its_installed_in_a_room_once_and_rooms_run_that(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(data=tmp_path / "data")
    monkeypatch.setattr("wick.room.shutil.which", lambda name: None)
    installing = Installing({"claude": "#!/bin/sh\n"})
    monkeypatch.setattr("wick.room.run", installing)
    assert room.claude_binary(config) == config.installed / "claude" / "claude"
    room.ensure_claude(config)
    assert (config.claude / "claude").read_text() == "#!/bin/sh\n"
    assert room.claude_binary(config) == config.installed / "claude" / "claude"
    [asked] = installing.asked
    assert asked[: asked.index(room.IMAGE)] == tuple(room.installing(config.installed / "claude")[:-1])
    assert asked[asked.index(room.IMAGE) + 1 :] == ("sh", "-c", room.INSTALL_CLAUDE)
    assert f"{room.CLAUDE_INSTALLER} | bash -s stable" in room.INSTALL_CLAUDE
    mounted = [asked[at + 1] for at, arg in enumerate(asked) if arg == "-v"]
    assert mounted == [f"{config.installed / 'claude'}:/out:rw"]  # nothing else of the machine's


def test_the_machines_own_claude_code_is_what_rooms_run_where_it_has_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(data=tmp_path / "data")
    own = tmp_path / "bin" / "claude"
    own.parent.mkdir()
    own.write_text("#!/bin/sh\n")
    monkeypatch.setattr("wick.room.shutil.which", lambda name: str(own) if name == "claude" else None)
    monkeypatch.setattr("wick.room.run", lambda *a, **k: pytest.fail(f"installed {a}"))
    assert room.claude_binary(config) == own
    assert room.claude_login(config) == [str(own), "setup-token"]


def test_without_claude_code_on_the_machine_its_token_is_made_in_a_room_that_keeps_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(data=tmp_path / "data")
    (config.installed / "claude").mkdir(parents=True)
    (config.installed / "claude" / "claude").write_text("#!/bin/sh\n")
    monkeypatch.setattr("wick.room.shutil.which", lambda name: None)
    asked = room.claude_login(config)
    assert asked[:3] == ["podman", "run", "--rm"]
    assert asked[-2:] == [f"{room.CLAUDE}/claude", "setup-token"]
    mounted = [asked[at + 1] for at, arg in enumerate(asked) if arg == "-v"]
    assert mounted == [f"{config.installed / 'claude'}:{room.CLAUDE}:ro"]


CODEX_PACKAGE = "lib/node_modules/@openai/codex/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl"


def test_without_codex_on_the_machine_its_installed_from_npm_in_a_room_and_again_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(data=tmp_path / "data")
    monkeypatch.setattr("wick.room.shutil.which", lambda name: None)
    for version in ("0.1.0", "0.2.0"):
        installing = Installing(
            {
                room.CODEX_FROM_NPM: "",
                f"{CODEX_PACKAGE}/codex-package.json": {"version": version},
                f"{CODEX_PACKAGE}/bin/codex": version,
            }
        )
        monkeypatch.setattr("wick.room.run", installing)
        if version == "0.1.0":
            room.ensure_codex(config)  # installs it, as wick starts, since there's none
        else:
            room.install_codex(config)  # `wick install`, to have a newer one
            room.ensure_codex(config)
        [asked] = installing.asked
        npm = asked[asked.index(room.IMAGE) + 1 :]
        assert npm[:5] == ("npm", "install", "--global", "--prefix", "/out")
        assert "--min-release-age=3" in npm and npm[-1] == "@openai/codex"
        assert (config.codex_files / "current" / "bin" / "codex").read_text() == version
        assert room.codex_package(config) == config.installed / "codex" / CODEX_PACKAGE
    assert {each.name for each in config.installed.iterdir()} == {"codex"}  # nothing half-made beside it
    assert {each.name for each in config.codex_files.iterdir()} == {"0.2.0", "current"}


def test_codex_that_fails_to_install_leaves_the_one_before_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(data=tmp_path / "data")
    before = config.installed / "codex" / room.CODEX_FROM_NPM
    before.parent.mkdir(parents=True)
    before.write_text("before")

    def fails(*args: str, **_: object) -> str:
        out = Path(next(arg for arg in args if arg.endswith(":/out:rw")).removesuffix(":/out:rw"))
        (out / "half").write_text("")
        msg = "npm: no"
        raise RuntimeError(msg)

    monkeypatch.setattr("wick.room.run", fails)
    with pytest.raises(RuntimeError, match="npm: no"):
        room.install_codex(config)
    assert before.read_text() == "before"
    assert {each.name for each in config.installed.iterdir()} == {"codex"}


@in_podman
def test_walls_set_from_beside_a_real_room_refuse_the_machines_services_and_root_in_it_cant_change_them() -> None:
    """A service of the machine's on every address, which a room reaches without walls, as was measured before them."""
    name = f"hearth-test-walls-{time.time_ns()}-{next(ids)}"
    podman = lambda *args: subprocess.run(["podman", *args], capture_output=True, text=True, check=False)  # noqa: E731
    with socket.create_server(("0.0.0.0", 0)) as service:
        reach = (
            "import socket, time\n"
            "s = socket.socket(); s.settimeout(5); began = time.monotonic()\n"
            f"try:\n    s.connect(('host.containers.internal', {service.getsockname()[1]})); print('reached')\n"
            "except OSError as e:\n    print(type(e).__name__, round(time.monotonic() - began, 1))\n"
        )
        try:
            made = podman("run", "-d", "--name", name, "--init", room.IMAGE, "sleep", "1h")
            assert made.returncode == 0, made.stderr
            assert podman("exec", name, "python3", "-c", reach).stdout.split() == ["reached"]  # no walls yet
            room.set_walls(name)
            refused, took = podman("exec", name, "python3", "-c", reach).stdout.split()
            assert refused == "OSError" and float(took) < 1  # refused at once, saying so, not waited out
            changed = podman("exec", name, "nft", "flush", "ruleset")
            assert changed.returncode != 0 and "Operation not permitted" in changed.stderr
            assert podman("exec", name, "python3", "-c", reach).stdout.split()[0] == "OSError"  # they hold
        finally:
            podman("rm", "-f", "-t", "0", name)
