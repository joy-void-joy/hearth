"""The disk rooms share: their homes, on a filesystem of their own.

With `disk_pool` set, `agents/` is a filesystem of its own of that size: an XFS
image beside it (`rooms.img`), mounted there. Every room's home is in it, so
rooms share that much disk between them and nothing of whoever runs hearth's
does: as it fills, what rooms write fails as it would on a full disk, and the
machine's own disk is untouched. With `disk`, each living agent's home holds at
most that much of it. XFS counts what's in a folder marked as a project of its
own, and each home is one (`fence`), marked as it's made, by wick, from the
machine's own namespace: from a room's, the kernel refuses to change a mark. In
a room, `df ~` says what its home holds, of what it may.

It's XFS, where the machine's disk is ext4, for its reflinks too: a home handed
on is a copy that shares what it holds with the one it came from, until either
changes it, rather than a second copy.

Making it takes root, once: `wick disk` says how, and `wick disk move` then
brings in the homes from before it, sharing what's the same between them.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import shutil
import stat
import struct
import subprocess
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from wick.config import Config

PROJECTS = 1000
"""An agent's home is XFS project `PROJECTS + <id>`. Project 0 is that of whatever is in none, which has no limit."""
IMAGE = "rooms.img"
BEFORE = "agents-before"
"""Where `agents/` is moved to as its pool is made, for `wick disk move` to bring in: kept until you delete it."""
SHARED_FROM = 1 << 20
"""The smallest file `wick disk move` looks for another copy of: the many smaller ones hold little."""
CHUNK = 16 << 20
"""How much of a file the kernel is asked to share at once."""

FS_IOC_FSGETXATTR = 0x801C581F
FS_IOC_FSSETXATTR = 0x401C5820
FS_XFLAG_PROJINHERIT = 0x200
FSXATTR = struct.Struct("=5I8x")
"""`struct fsxattr`: flags, extent size, extents, project, copy-on-write extent size."""
FIDEDUPERANGE = 0xC0189436
DEDUPE = struct.Struct("=QQHHI")
"""`struct file_dedupe_range`: where in the source, how much, and how many copies follow."""
DEDUPE_INFO = struct.Struct("=qQQiI")
"""`struct file_dedupe_range_info`: the copy, where in it, how much came to be shared, and whether it was the same."""


def project(agent_id: int) -> int:
    return PROJECTS + agent_id


@dataclass(frozen=True)
class Mount:
    at: Path
    kind: str
    options: frozenset[str]


def mount_of(path: Path, mountinfo: Path = Path("/proc/self/mountinfo")) -> Mount | None:
    """The mount `path` is on, as this namespace sees it: of those it's under, the deepest, and the last made there."""
    path = path.resolve()
    found: Mount | None = None
    for line in mountinfo.read_text().splitlines():
        fields = line.split(" ")
        dash = fields.index("-")
        at = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4]))
        if path.is_relative_to(at) and (found is None or len(at.parts) >= len(found.at.parts)):
            found = Mount(at, fields[dash + 1], frozenset(fields[dash + 3].split(",") + fields[5].split(",")))
    return found


def counts(mount: Mount | None) -> bool:
    """Whether a mount holds each project to its limit: XFS, mounted with `prjquota`."""
    return mount is not None and mount.kind == "xfs" and "prjquota" in mount.options


def pooled(config: Config, mountinfo: Path = Path("/proc/self/mountinfo")) -> bool:
    """Whether rooms' homes are on a pool of their own: `agents/` a filesystem by itself, holding each to its limit."""
    mount = mount_of(config.agents, mountinfo)
    return mount is not None and mount.at == config.agents.resolve() and counts(mount)


def ready(config: Config) -> None:
    """Refuse to start any room while its home would be anywhere but the pool `disk_pool` says it's on, since there an
    agent would wake to a home that's empty, and theirs would come back beneath it once the pool did."""
    if config.disk_pool and not pooled(config):
        sys.exit(
            f"wick: disk_pool is set, but {config.agents} isn't the pool rooms' homes are on: `wick disk` says how"
        )


def fence(home: Path, agent_id: int) -> None:
    """Mark an agent's home as their project, so that what's made in it from now on counts toward their limit, which
    what's in it already doesn't: a home is fenced as it's made, before anything is put in it. Only its owner can, from
    the machine's own namespace."""
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        held = bytearray(FSXATTR.size)
        fcntl.ioctl(fd, FS_IOC_FSGETXATTR, held)
        flags, extent, extents, was, cow = FSXATTR.unpack(held)
        if was != project(agent_id) or not flags & FS_XFLAG_PROJINHERIT:
            wanted = FSXATTR.pack(flags | FS_XFLAG_PROJINHERIT, extent, extents, project(agent_id), cow)
            fcntl.ioctl(fd, FS_IOC_FSSETXATTR, wanted)
    finally:
        os.close(fd)


def fenced(home: Path) -> int | None:
    """The agent whose project a home is, if it's one."""
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        held = bytearray(FSXATTR.size)
        fcntl.ioctl(fd, FS_IOC_FSGETXATTR, held)
    finally:
        os.close(fd)
    flags, _, _, marked, _ = FSXATTR.unpack(held)
    return marked - PROJECTS if flags & FS_XFLAG_PROJINHERIT and marked >= PROJECTS else None


def holds(path: Path) -> tuple[int, int]:
    """What the filesystem a folder is on holds, and its size, in bytes: for a fenced home, its own, of its limit, but
    for what `home_holds` says."""
    found = os.statvfs(path)
    return (found.f_blocks - found.f_bfree) * found.f_frsize, found.f_blocks * found.f_frsize


SAME_FREE = 64 << 20
"""How near a home's free space is to the pool's for it to be the pool's: they're read a moment apart."""


def home_holds(home: Path, pool_free: int) -> tuple[int, bool, int]:
    """What a fenced home holds, whether that's exact, and its limit. XFS says a home has free what its limit leaves
    it, or what the pool has free if that's less: then what it holds is only known to be at most what this says."""
    held, limit = holds(home)
    return held, limit - held < pool_free - SAME_FREE, limit


def size_of(text: str) -> int:
    """`300g` as bytes, as podman and XFS take it: k, m, g and t are 1024 of the one before."""
    found = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kmgt]?)b?\s*", text.lower())
    if found is None:
        msg = f"{text!r} isn't a size, such as 300g"
        raise ValueError(msg)
    return int(float(found[1]) * 1024 ** " kmgt".index(found[2] or " "))


def shown(size: float) -> str:
    for unit in ("B", "K", "M", "G"):
        if size < 1024:
            return f"{size:.0f}{unit}" if unit == "B" or size >= 10 else f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}T"


def share(source: Path, copy: Path) -> int:
    """Have `copy` share `source`'s blocks wherever the two hold the same bytes, which the kernel checks for itself, so
    nothing that differs is lost. Return how many bytes they share now. One the kernel won't share, it's left as it is:
    sharing only saves space, so nothing stops for it. That includes one that's `source` itself under another name, a
    hard link, as uv makes between its cache and what it installs."""
    shared = 0
    src = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        dst = os.open(copy, os.O_RDWR | os.O_NOFOLLOW)
        try:
            one, other = os.fstat(src), os.fstat(dst)
            if (one.st_dev, one.st_ino) == (other.st_dev, other.st_ino) or one.st_size != other.st_size:
                return 0
            for at in range(0, one.st_size, CHUNK):
                length = min(CHUNK, one.st_size - at)
                asked = bytearray(DEDUPE.pack(at, length, 1, 0, 0) + DEDUPE_INFO.pack(dst, at, 0, 0, 0))
                try:
                    fcntl.ioctl(src, FIDEDUPERANGE, asked)
                except OSError:
                    return shared  # a filesystem that shares no blocks, or a file it won't
                _, _, done, status, _ = DEDUPE_INFO.unpack_from(asked, DEDUPE.size)
                if status < 0:
                    return shared
                shared += done if status == 0 else 0
        finally:
            os.close(dst)
    finally:
        os.close(src)
    return shared


def large_files(folder: Path) -> Iterator[Path]:
    """The files in a folder worth looking for another copy of, links not followed."""
    for top, folders, files in os.walk(folder):
        folders.sort()
        for name in sorted(files):
            path = Path(top) / name
            found = path.lstat()
            if stat.S_ISREG(found.st_mode) and found.st_size >= SHARED_FROM:
                yield path


def bring_in(before: Path | str, after: Path | str, ids: Sequence[int]) -> dict[str, int]:
    """Copy each agent's home from `before` into `after`, already made and fenced, owners and all, and have each large
    file share the blocks of one with the same name and size brought in before it, where they're the same. Run in
    podman's namespace, where every file of every room can be read. Return what was copied, and what's shared."""
    before, after = Path(before), Path(after)
    seen: dict[tuple[str, int], Path] = {}
    counted: set[tuple[int, int]] = set()
    copied = shared = 0
    for agent_id in ids:
        source, home = before / str(agent_id) / "home", after / str(agent_id) / "home"
        if not source.is_dir():
            continue
        subprocess.run(["cp", "-a", "--reflink=auto", f"{source}/.", f"{home}/"], check=True)
        for path in large_files(home):
            found = path.lstat()
            if (found.st_dev, found.st_ino) in counted:
                continue  # a hard link of a file already here, holding nothing more
            counted.add((found.st_dev, found.st_ino))
            size = found.st_size
            copied += size
            first = seen.setdefault((path.name, size), path)
            if first != path:
                shared += share(first, path)
        print(f"wick: brought in agent {agent_id}'s home", file=sys.stderr, flush=True)
    return {"copied": copied, "shared": shared}


def awake_rooms() -> list[str]:
    found = subprocess.run(
        ["podman", "ps", "--filter", "name=^hearth-", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return found.stdout.split()


def move(config: Config, living: set[int], *, wick_running: bool) -> str:
    """Bring every agent's folder from `agents-before/` into the pool: their home, fenced first where they're living,
    their login, and the folders wick makes again. Every room is asleep for it, and wick stopped."""
    before = config.data / BEFORE
    if not pooled(config):
        sys.exit(f"wick: {config.agents} isn't a pool of its own yet: `wick disk` says how to make it")
    if not before.is_dir():
        sys.exit(f"wick: there's no {before} to bring homes in from")
    if wick_running:
        sys.exit("wick: stop wick serve first")
    if awake := awake_rooms():
        sys.exit(f"wick: these rooms are awake: {' '.join(awake)}")
    ids = sorted(int(each.name) for each in before.iterdir() if each.name.isdigit())
    over = []
    for agent_id in sorted(living & set(ids)) if config.disk else ():
        home = before / str(agent_id) / "home"
        held = int(run_unshared("du", "-sB1", str(home)).split()[0])
        if held > size_of(config.disk):
            over.append(f"agent {agent_id} ({shown(held)})")
    if over:
        sys.exit(f"wick: these homes hold more than disk ({config.disk}) lets one: {', '.join(over)}. Raise it first.")
    for agent_id in ids:
        unmount_lent(before / str(agent_id) / "lent")
        was, now = before / str(agent_id), config.agents / str(agent_id)
        (now / "home").mkdir(parents=True, exist_ok=True)
        if agent_id in living:
            fence(now / "home", agent_id)
        for each in was.iterdir():
            if each.is_file() and not each.is_symlink():
                shutil.copy2(each, now / each.name)  # their login on hearth, and what wick writes again anyway
        for made in ("lent", "pipes"):
            (now / made).mkdir(exist_ok=True)
    done = subprocess.run(
        ["podman", "unshare", sys.executable, "-c", BRING_IN, str(before), str(config.agents), *map(str, ids)],
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        sys.exit(
            f"wick: bringing the homes in stopped partway. What's in {before} is as it was: `wick disk move` again carries on"
        )
    said = json.loads(done.stdout.splitlines()[-1])
    return (
        f"Every agent's folder is in the pool now, {shown(said['copied'])} of it in files of a megabyte or more, "
        f"{shown(said['shared'])} of that held once for two homes or more. wick can start. Once you've seen their homes "
        f"there, `wick disk` says how to delete {before}."
    )


BRING_IN = (
    "import json, sys; from wick.disk import bring_in; "
    "print(json.dumps(bring_in(sys.argv[1], sys.argv[2], [int(each) for each in sys.argv[3:]])))"
)


def run_unshared(*args: str) -> str:
    return subprocess.run(["podman", "unshare", *args], capture_output=True, text=True, check=True).stdout


def unmount_lent(lent: Path) -> None:
    """Take whatever is lent from under an agent's old `/lent`, in podman's namespace, so that nothing deleting the
    folder it's in reaches what's lent."""
    for _ in range(20):
        if subprocess.run(["podman", "unshare", "mountpoint", "-q", str(lent)], check=False).returncode != 0:
            break
        subprocess.run(["podman", "unshare", "umount", "-R", "--lazy", str(lent)], check=False)


def steps(config: Config) -> str:
    """What whoever runs hearth runs as root, once, to make rooms' pool: with wick stopped and every room asleep."""
    data, user = config.data, os.environ.get("USER") or str(os.getuid())
    image, agents, before = data / IMAGE, config.agents, data / BEFORE
    limit = (
        f"xfs_quota -x -c {shlex.quote(f'limit -p -d bhard={config.disk.lower()}')} {agents}\n" if config.disk else ""
    )
    line = f"{image} {agents} xfs loop,discard,prjquota,nofail,x-systemd.requires-mounts-for={data} 0 0"
    return (
        "# As root, with `wick serve` stopped and every room asleep. The image takes only what rooms hold: discard\n"
        "# gives back to the disk what's deleted in it. `agents/` is left empty and unchangeable beneath the pool, so\n"
        "# nothing is written there while it isn't mounted.\n"
        f"set -eu\n"
        f"truncate -s {config.disk_pool.upper()} {image}\n"
        f"mkfs.xfs -q -m reflink=1 {image}\n"
        f"mv {agents} {before}\n"
        f"mkdir {agents}\n"
        f"chattr +i {agents}\n"
        f"echo {shlex.quote(line)} >> /etc/fstab\n"
        f"systemctl daemon-reload\n"
        f"mount {agents}\n"
        f"chown {user}: {agents}\n"
        f"{limit}"
    )


def report(config: Config, living: dict[int, str]) -> str:
    """How rooms' disk stands, and what's left to do for it to be as config.toml says."""
    if not config.disk_pool:
        return (
            "Rooms' homes are on the machine's own disk, with nothing between them and it. With disk_pool in "
            "config.toml (and disk, for each home), `wick disk` says how to give them a disk of their own."
        )
    before = config.data / BEFORE
    if not pooled(config):
        return (
            f"Rooms' homes aren't on a pool of their own yet. To make one of {config.disk_pool}, run this as root:\n\n"
            f"{steps(config)}\n"
            f"Then, as you, `wick disk move` brings in their homes from {before}, and wick can start again."
        )
    used, size = holds(config.agents)
    lines = [f"Rooms' homes share {shown(size)}: {shown(used)} held, {shown(size - used)} free."]
    if size < size_of(config.disk_pool) * 0.95:  # XFS keeps some of it for itself
        lines.append(
            f"disk_pool says {config.disk_pool}: as root, `truncate -s {config.disk_pool.upper()} {config.data / IMAGE}`, "
            f"`losetup -c $(findmnt -no SOURCE {config.agents})` and `xfs_growfs {config.agents}` make it so."
        )
    other: list[int] = []
    for agent_id, name in sorted(living.items()):
        home = config.agents / str(agent_id) / "home"
        if not home.is_dir():
            continue
        if fenced(home) != agent_id:
            lines.append(f"- {name}: not fenced, so not held to a limit of its own")
            continue
        held, exact, limit = home_holds(home, size - used)
        of = shown(limit) if limit < size else "the pool"
        lines.append(f"- {name}: {shown(held)} of {of}" if exact else f"- {name}: less than {shown(held)} of {of}")
        if config.disk and limit < size and abs(limit - size_of(config.disk)) > size_of(config.disk) / 100:
            other.append(project(agent_id))
    if other:
        each = " ".join(f"-c {shlex.quote(f'limit -p bhard={config.disk.lower()} {p}')}" for p in other)
        lines.append(
            f"disk says {config.disk}, which homes already held to another limit keep. As root, "
            f"`xfs_quota -x {each} {config.agents}` gives them that, and "
            f"`xfs_quota -x -c {shlex.quote(f'limit -p -d bhard={config.disk.lower()}')} {config.agents}` homes to come."
        )
    if before.is_dir():
        lines.append(
            f"The homes from before the pool are still in {before}. `wick disk move` brings them in, if it hasn't; once "
            f"you've seen them in the pool, `podman unshare rm -rf {before}` deletes them, after "
            f"`podman unshare findmnt -rn -o TARGET | grep {shlex.quote(str(before))}` shows nothing is mounted there."
        )
    return "\n".join(lines)
