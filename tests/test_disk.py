"""Rooms' disk: their homes on a filesystem of their own, each fenced as it's made. What XFS itself does (a fence
inherited, a limit held to from a room's namespace too, reflinks between rooms' mounts, discard) was seen on this
machine's kernel in a VM as this was written, since none of it can be made without root; these check wick's side."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from wick import disk, room
from wick.config import Config


def mountinfo(tmp_path: Path, *mounts: tuple[str, str, str]) -> Path:
    """A /proc/self/mountinfo of these mounts, at, kind and options, in the order they were made."""
    lines = [
        f"{n + 20} 1 0:{n} / {at.replace(' ', '\\040')} rw,relatime shared:{n} - {kind} /dev/x{n} rw,{options}"
        for n, (at, kind, options) in enumerate(mounts)
    ]
    path = tmp_path / "mountinfo"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_the_mount_a_folder_is_on_is_the_deepest_and_the_last_made_there(tmp_path: Path) -> None:
    info = mountinfo(
        tmp_path,
        ("/", "ext4", "errors=remount-ro"),
        ("/data", "ext4", ""),
        ("/data/my hearth/agents", "ext4", ""),
        ("/data/my hearth/agents", "xfs", "inode64,prjquota"),
    )
    found = disk.mount_of(Path("/data/my hearth/agents/7/home"), info)
    assert found is not None and found.at == Path("/data/my hearth/agents") and found.kind == "xfs"
    assert disk.counts(found)
    elsewhere = disk.mount_of(Path("/data/elsewhere"), info)
    assert elsewhere is not None and elsewhere.at == Path("/data") and not disk.counts(elsewhere)


def test_homes_are_on_their_pool_only_where_agents_is_xfs_holding_projects_to_limits(tmp_path: Path) -> None:
    config = Config(data=tmp_path / "hearth")
    agents = str(config.agents)
    assert disk.pooled(config, mountinfo(tmp_path, ("/", "ext4", ""), (agents, "xfs", "prjquota")))
    assert not disk.pooled(config, mountinfo(tmp_path, ("/", "ext4", ""), (agents, "xfs", "pqnoenforce")))
    assert not disk.pooled(config, mountinfo(tmp_path, ("/", "ext4", ""), (agents, "ext4", "prjquota")))
    on_one_bigger = mountinfo(tmp_path, ("/", "xfs", "prjquota"))
    assert not disk.pooled(config, on_one_bigger), "homes on it are fenced, but they share it with everything else"
    assert disk.counts(disk.mount_of(config.agents, on_one_bigger))


def test_no_room_starts_while_its_home_isnt_on_the_pool_disk_pool_names(tmp_path: Path) -> None:
    disk.ready(Config(data=tmp_path))
    with pytest.raises(SystemExit, match="isn't the pool"):
        disk.ready(Config(data=tmp_path, disk_pool="300g"))


def test_a_home_is_fenced_as_its_made_before_anything_is_in_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = Config(data=tmp_path)
    fenced: list[tuple[int, list[str]]] = []

    def fence(home: Path, agent_id: int) -> None:
        fenced.append((agent_id, sorted(each.name for each in home.iterdir())))

    monkeypatch.setattr("wick.disk.fence", fence)
    monkeypatch.setattr("wick.disk.counts", lambda mount: False)
    room.prepare_home(config, 1, "ada")
    assert fenced == [], "on a disk that counts no projects, there's nothing to fence"
    monkeypatch.setattr("wick.disk.counts", lambda mount: True)
    home = room.prepare_home(config, 2, "bo")
    assert fenced == [(2, [])], "what's made before the fence would count toward no limit"
    assert (home / "notes").is_dir()


def test_sizes_are_as_podman_and_xfs_take_them() -> None:
    assert disk.size_of("300g") == 300 * 2**30
    assert disk.size_of(" 60G ") == 60 * 2**30
    assert disk.size_of("1.5t") == int(1.5 * 2**40)
    assert disk.size_of("512m") == 512 * 2**20
    with pytest.raises(ValueError, match="isn't a size"):
        disk.size_of("lots")
    assert disk.shown(88 * 2**30) == "88G" and disk.shown(int(2.5 * 2**30)) == "2.5G" and disk.shown(300) == "300B"


def test_the_steps_to_make_the_pool_make_it_where_wick_looks_for_it(tmp_path: Path) -> None:
    config = Config(data=tmp_path / "hearth", disk_pool="300g", disk="80g")
    said = disk.steps(config)
    agents = config.agents
    assert f"truncate -s 300G {tmp_path}/hearth/rooms.img" in said
    assert "mkfs.xfs -q -m reflink=1" in said
    assert f"mv {agents} {tmp_path}/hearth/agents-before" in said
    assert f"chattr +i {agents}" in said, "so nothing is written beneath the pool while it isn't mounted"
    assert f"rooms.img {agents} xfs loop,discard,prjquota,nofail" in said
    assert f"xfs_quota -x -c 'limit -p -d bhard=80g' {agents}" in said
    assert "xfs_quota" not in disk.steps(Config(data=tmp_path / "hearth", disk_pool="300g"))


def test_wick_disk_says_how_to_make_the_pool_until_its_there(tmp_path: Path) -> None:
    assert "disk_pool" in disk.report(Config(data=tmp_path), {})
    said = disk.report(Config(data=tmp_path, disk_pool="300g"), {})
    assert "aren't on a pool of their own yet" in said and "mkfs.xfs" in said and "`wick disk move`" in said


def test_a_home_the_pool_has_less_free_for_than_its_limit_is_said_to_hold_less_than_it_seems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """XFS says a home has free the less of what its limit leaves it and what the pool has free: so with the pool at
    140G free, every home of less than 10G seemed to hold 9.5G of 150G, on 30 December 2026."""
    config = Config(data=tmp_path, disk_pool="400g", disk="150g")
    for agent_id in (1, 31):
        (config.agents / str(agent_id) / "home").mkdir(parents=True)
    g = 2**30
    free = {"agents": 140 * g, "1": 140 * g, "31": 44 * g}
    size = {"agents": 400 * g, "1": 150 * g, "31": 150 * g}

    def statvfs(path: Path) -> os.statvfs_result:
        at = Path(path).name if Path(path).name == "agents" else Path(path).parent.name
        return os.statvfs_result((4096, 4096, size[at] // 4096, free[at] // 4096, free[at] // 4096, 0, 0, 0, 0, 255))

    monkeypatch.setattr("os.statvfs", statvfs)
    monkeypatch.setattr("wick.disk.pooled", lambda config: True)
    monkeypatch.setattr("wick.disk.fenced", lambda home: int(home.parent.name))
    said = disk.report(config, {1: "ada", 31: "bo"})
    assert "Rooms' homes share 400G: 260G held, 140G free." in said
    assert "- ada: less than 10G of 150G" in said
    assert "- bo: 106G of 150G" in said


def make_before(tmp_path: Path) -> Config:
    config = Config(data=tmp_path / "hearth", disk_pool="300g")
    for agent_id in (4, 31):
        was = config.data / disk.BEFORE / str(agent_id)
        (was / "home" / "anime").mkdir(parents=True)
        (was / "home" / "anime" / "weights.gguf").write_bytes(b"w" * (2 << 20))
        (was / "lent").mkdir()
        (was / "pipes").mkdir()
        (was / "wake.sh").write_text("#!/bin/sh\n")
        (was / "hearth-login").write_text("secret")
        (was / "hearth-login").chmod(0o600)
    home = config.data / disk.BEFORE / "31" / "home"
    (home / "notes").mkdir()
    (home / "notes" / "next.md").write_text("count the bees")
    (home / "link").symlink_to("/etc/passwd")
    config.agents.mkdir(parents=True)
    return config


def test_bringing_homes_in_copies_each_as_it_is(tmp_path: Path) -> None:
    config = make_before(tmp_path)
    for agent_id in (4, 31):
        (config.agents / str(agent_id) / "home").mkdir(parents=True)
    said = disk.bring_in(config.data / disk.BEFORE, config.agents, [4, 31, 99])
    home = config.agents / "31" / "home"
    assert (home / "notes" / "next.md").read_text() == "count the bees"
    assert (home / "link").is_symlink() and os.readlink(home / "link") == "/etc/passwd"
    assert (home / "anime" / "weights.gguf").read_bytes() == b"w" * (2 << 20)
    assert said == {"copied": 4 << 20, "shared": 0}, "a disk that shares no blocks has none shared, and loses nothing"


def test_a_file_the_kernel_wont_share_is_left_as_it_is_and_nothing_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As uv's cache and what it installs are one file under two names, which the kernel won't share with itself: the
    first move stopped there, on 30 December 2026."""
    source = tmp_path / "ruff"
    source.write_bytes(b"r" * (2 << 20))
    (tmp_path / "linked").hardlink_to(source)
    (tmp_path / "copy").write_bytes(b"r" * (2 << 20))
    asked: list[Path] = []

    def refused(fd: int, request: int, buffer: bytearray) -> None:
        asked.append(Path(os.readlink(f"/proc/self/fd/{fd}")))
        buffer[disk.DEDUPE.size :] = disk.DEDUPE_INFO.pack(0, 0, 0, -22, 0)  # EINVAL, for this file alone

    monkeypatch.setattr("fcntl.ioctl", refused)
    assert disk.share(source, tmp_path / "linked") == 0 and asked == [], "it's the same file: nothing to ask"
    assert disk.share(source, tmp_path / "copy") == 0 and asked == [source]
    assert (tmp_path / "copy").read_bytes() == b"r" * (2 << 20)


def test_bringing_homes_in_counts_a_hard_linked_file_once(tmp_path: Path) -> None:
    config = make_before(tmp_path)
    home = config.data / disk.BEFORE / "31" / "home"
    (home / ".cache").mkdir()
    (home / ".cache" / "weights.gguf").hardlink_to(home / "anime" / "weights.gguf")
    for agent_id in (4, 31):
        (config.agents / str(agent_id) / "home").mkdir(parents=True)
    said = disk.bring_in(config.data / disk.BEFORE, config.agents, [4, 31])
    assert said["copied"] == 4 << 20
    copied = config.agents / "31" / "home"
    assert (copied / ".cache" / "weights.gguf").stat().st_ino == (copied / "anime" / "weights.gguf").stat().st_ino


def test_moving_waits_for_the_pool_wick_and_every_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_before(tmp_path)
    with pytest.raises(SystemExit, match="isn't a pool of its own yet"):
        disk.move(config, {31}, wick_running=False)
    monkeypatch.setattr("wick.disk.pooled", lambda config: True)
    with pytest.raises(SystemExit, match="stop wick serve"):
        disk.move(config, {31}, wick_running=True)
    monkeypatch.setattr("wick.disk.awake_rooms", lambda: ["hearth-agent-31"])
    with pytest.raises(SystemExit, match="hearth-agent-31"):
        disk.move(config, {31}, wick_running=False)
    assert not any(config.agents.iterdir()), "nothing is brought in until it can all be"


def test_moving_refuses_a_living_home_that_holds_more_than_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(data=make_before(tmp_path).data, disk_pool="300g", disk="60g")
    monkeypatch.setattr("wick.disk.pooled", lambda config: True)
    monkeypatch.setattr("wick.disk.awake_rooms", list)
    held = {"4": 88 << 30, "31": 57 << 30}
    monkeypatch.setattr("wick.disk.run_unshared", lambda *args: f"{held[Path(args[-1]).parent.name]}\t{args[-1]}\n")
    with pytest.raises(SystemExit, match=r"agent 31 \(57G\)\. Raise it first"):
        disk.move(Config(data=config.data, disk_pool="300g", disk="50g"), {31}, wick_running=False)
    monkeypatch.setattr("wick.disk.fence", lambda home, agent_id: None)
    monkeypatch.setattr("wick.disk.unmount_lent", lambda lent: None)
    monkeypatch.setattr("subprocess.run", unshared)
    disk.move(config, {31}, wick_running=False)  # agent 4 has ended, and holds no limit of their own


def unshared(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """`podman unshare` as it is for a test: the command alone, as whoever runs the tests."""
    if args[:2] == ["podman", "unshare"]:
        assert args[2] in (sys.executable, "du"), args
        args = args[2:]
    return RUN(args, **kwargs)


RUN = subprocess.run


def test_moving_brings_each_folder_in_fencing_the_living_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_before(tmp_path)
    fenced: list[tuple[int, list[str]]] = []
    monkeypatch.setattr("wick.disk.pooled", lambda config: True)
    monkeypatch.setattr("wick.disk.awake_rooms", list)
    monkeypatch.setattr("wick.disk.unmount_lent", lambda lent: None)
    monkeypatch.setattr(
        "wick.disk.fence", lambda home, agent_id: fenced.append((agent_id, [e.name for e in home.iterdir()]))
    )
    monkeypatch.setattr("subprocess.run", unshared)
    said = disk.move(config, {31}, wick_running=False)
    assert fenced == [(31, [])], "a home is fenced before anything is copied into it, and only a living agent's"
    now = config.agents / "31"
    assert (now / "home" / "notes" / "next.md").read_text() == "count the bees"
    assert (now / "hearth-login").read_text() == "secret"
    assert stat.S_IMODE((now / "hearth-login").stat().st_mode) == 0o600
    assert (now / "lent").is_dir() and not any((now / "lent").iterdir())
    assert (now / "pipes").is_dir()
    assert (config.agents / "4" / "home" / "anime" / "weights.gguf").is_file()
    assert "4.0M of it in files of a megabyte or more, 0B of that held once" in said
    assert (config.data / disk.BEFORE / "31" / "home" / "notes" / "next.md").exists(), "what's before stays as it was"


def test_moving_knows_wick_serve_runs_without_its_pid_file(tmp_path: Path) -> None:
    from wick import cli

    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "cmdline").write_bytes(
        b"/home/me/hearth/.venv/bin/python\0/home/me/hearth/.venv/bin/wick\0serve\0"
    )
    (tmp_path / "8").mkdir()
    (tmp_path / "8" / "cmdline").write_bytes(b"vim\0wick-serve-notes.md\0")
    assert cli.any_serving(tmp_path)
    (tmp_path / "7" / "cmdline").write_bytes(b"/home/me/hearth/.venv/bin/wick\0agents\0")
    assert not cli.any_serving(tmp_path)
