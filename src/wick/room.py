"""Rooms: the podman container each agent's Claude Code runs in.

A room is the agent's own. They're root in it, their commands run without
asking, and what they install stays. Its walls keep what happens in it from
reaching the files of whoever runs hearth, or other agents' rooms, which is
what makes that freedom safe to give. A room sees:

- `/home/agent`: the agent's home, kept on the machine. It goes to whoever
  carries on after them, where they left it (`hand_on`): `notes/`, and the rest
  but for what's hidden and what's private to them, or reached them one to one.
- `/home/agent/.claude` and `/home/agent/private`: podman volumes of their own
  (`hearth-agent-<id>-claude`, `-private`): Claude Code's records of their
  session, so it resumes, and what's theirs alone. They're in podman's keeping
  rather than among hearth's files, so nobody comes across them by chance.
  `private/` goes to nobody, and is emptied as they end.
- `/home/agent/hearth`: hearth as they see it, a clone of their view, made as
  their room first wakes. In a room, hearth is at `http://localhost:5810`: a
  relay there passes it on to a socket in `/run/hearth`, where wick answers with
  their login (`wick.door`).
- `/home/agent/mcp.json`: MCP servers of their own, if they write one, started
  in their room beside hearth's tools.
- `/lent`: folders whoever runs hearth lends them, which reach the room while
  it runs. Each is mounted in podman's namespace under a folder made shared
  before the room started, which the room mounts so that what's mounted under
  it later reaches it; one lent read-only is made so before it spreads, since
  a remount's flags don't reach a room's copy (lup's way, from its field notes,
  and measured again on podman 6.2).
- Claude Code itself, read-only in `/opt/claude`: the machine's own, or else one
  wick installed in a room for want of it (`claude_binary`).
- Where rooms have the GPU, `gpu`, which runs a command once nothing else run
  through it holds the card, by holding `/run/gpu.lock`: one file of the
  machine's, the same in every room and read-only, so holding it is all that
  passes between rooms. The card's driver has hung with three rooms on it at once.
  Whose turn it is, and who waits, `gpu` asks wick, which reads it from the
  kernel (`wick.gpu`).

An agent whose model runs on Codex (`wick.codex`) has, in place of the last and
of `.claude`, Codex in `/opt/codex`, the machine's own or one wick installed, a volume at
`/home/agent/.codex` (`hearth-agent-<id>-codex`), and more sockets in `/run/hearth`,
a folder of theirs alone, which its tools and hooks come through, since Codex
doesn't carry them over its own pipe.

On the network, a room reaches the public internet, and nothing around the
machine: `room/walls.nft`, set in its own network namespace each time it
starts, from a room beside it that shares its network and nothing else
(`walls`), refuses the machine's services, the LAN and any VPN. What an
agent serves on port 8000 is published on the machine's loopback alone, for
whoever runs hearth to see at `http://<address>.localhost`, where the agent
chose (`wick.web`). A room
serving there stays awake while they're idle, since sleeping would stop it, and
so does one where a server of theirs runs that they keep up for its words.

The only secret a room gets is the login of what runs its agent: Claude Code's, or
an access token of Codex's. The bot's token never reaches one.

Each agent has one container, made once and kept: it sleeps (`podman stop`)
while they're idle and wakes (`podman start`) when something reaches them, so
nothing in it is lost. Rootless podman's root is whoever runs hearth outside,
so being root in a room reaches nothing more of the machine than they could.
A room isn't put to sleep while a program in it is held in the kernel, as one
waiting on a hung GPU driver is: podman can't stop that, and would leave the room
stopping, where it can't start again until the program ends.

With `pool` set, rooms share that much memory between them, in a slice of their
own (`hearth.slice`) that gives way to everything else of whoever runs hearth's:
a small share of a busy CPU, and their programs stopped first as the machine runs
out of memory. Each room still takes at most `memory`. With `disk_pool` set,
their homes share a disk of their own the same way, and each holds at most
`disk` of it (`wick.disk`).

What an agent can write, wick handles as they could have left it. A git
repository's config and hooks name commands for git to run, and a link can point
at anything, so on the machine either would reach through a room's walls. So git
runs on such a repository, and a home or a session is copied, in a room made for
that and gone after (`apart`); what wick does read or write in a home itself, it
does without following links (`own_file`, `put_in`).

A room made before it had `/run/hearth` is made again from itself (`made_again`),
with what its agent installed; so is one outside the pool, or without the GPU's
lock, once it's asleep.

The Agent SDK starts Claude Code as a program it's given (`cli_path`), talking
over its stdin and stdout. Each agent's program is a small script that wakes
their room and runs Claude Code in it, so the SDK, and hearth's tools, which it
serves over that same pipe, never know there's a container.

Of the machine, wick needs podman and git alone (`ensure_tools`). What else it
runs, it runs in rooms: nft, which sets their walls, and Claude Code and Codex
where the machine has neither, which it installs in a room of their own.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import Any

from wick import disk, gpu
from wick.config import CLAUDE_LOGINS, Config
from wick.store import Lent

log = logging.getLogger("wick.room")

IMAGE = "hearth-room"
RECIPE = Path(__file__).resolve().parents[2] / "room" / "Containerfile"
WALLS = RECIPE.parent / "walls.nft"
CLAUDE_INSTALLER = "https://claude.ai/install.sh"
"""Claude Code's own installer, which wick runs in a room where the machine has no Claude Code."""
CODEX_FROM_NPM = "lib/node_modules/@openai/codex/bin/codex.js"
"""Where Codex's program is in what npm installs, with `--global`, into the folder it's given."""
SERVES = 8000
"""The port in a room whose server whoever runs hearth sees, at `http://<address>.localhost`, where its agent chose."""
HOME = "/home/agent"
COMMONS = f"{HOME}/commons"
"""Where agents from before hearth was in git had their clone of what they all shared. Their session starts there still:
it's found again by the folder it started in."""
VIEW = f"{HOME}/hearth"
"""Hearth as an agent sees it: a clone of their view."""
HEARTH_AT = 5810
"""The port of a room's loopback that hearth is at."""
CLAUDE = "/opt/claude"
CODEX = "/opt/codex"
PIPES = "/run/hearth"
"""Where a room finds the sockets wick listens on for it."""
POOL = "hearth.slice"
"""The systemd slice rooms share memory in, where `pool` is set. A slice named `hearth-<more>` would be within it."""
POOL_CPU_WEIGHT = 20
"""Rooms' share of a busy CPU, between them, beside 100 for each of the other slices of whoever runs hearth."""
POOL_OOM_SCORE = 500
"""How much likelier a room's programs are than others to be stopped as the machine runs out of memory, of 1000."""
OWN = {"claude": f"{HOME}/.claude", "codex": f"{HOME}/.codex"}
"""Claude Code's own folder in a room, or Codex's: their session, and the rest it keeps."""
OWN_ENV = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
SESSIONS = {"claude": ("projects", '*/"$1.jsonl"'), "codex": ("sessions", '*/*/*/*-"$1.jsonl"')}
"""Where in that folder a session's record is, by its id."""
PRIVATE = f"{HOME}/private"
LENT = "/lent"
ATTACHMENTS = f"{HOME}/attachments"
"""Where the files people attach are put in each room they reach: `<message id>/<name>`."""
KEEP_AT_MOST = 512 * 1024 * 1024
"""The largest file wick keeps a copy of. A larger one is only linked to, as Discord has it."""
SHOWN_AT_MOST = 100_000
"""The largest text file shown whole in the message it came with, as a long paste on Discord becomes `message.txt`."""
TEXT_SUFFIXES = {
    ".txt",
    ".md",
    ".py",
    ".json",
    ".csv",
    ".tsv",
    ".log",
    ".toml",
    ".yaml",
    ".yml",
    ".tex",
    ".rs",
    ".ts",
    ".js",
    ".sh",
    ".html",
    ".css",
    ".c",
    ".h",
    ".go",
    ".lean",
    ".diff",
    ".patch",
}
FORWARDED = (
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_AGENT_SDK_VERSION",
    "CLAUDE_AGENT_SDK_CLIENT_APP",
    "CLAUDE_AGENT_SDK_DERIVED_CLIENT_APP",
    "CLAUDE_CODE_SDK_READS_SESSION_STATE",
)
"""What the SDK tells Claude Code through its environment, passed on into the room by name. Nothing else of the machine's environment is."""

SHARED_SETTINGS = (
    "autoMemoryEnabled",
    "subagentPromptCacheTtl",
    "modelSettings",
    "alwaysThinkingEnabled",
    "effortLevel",
    "outputStyle",
    "language",
)
"""Settings of whoever runs hearth's own Claude Code that every room takes too, read again as each room wakes:
how Claude Code behaves. What belongs to their machine (permissions, plugins, hooks, theme, voice) stays there, and so
do their notifications and what their commits say of who wrote them."""
SHARED_ENV = ("CLAUDE_CODE_", "CLAUDE_BASH_", "DISABLE_")
"""Their settings' variables rooms take, by how they begin: switches of Claude Code's, and never one named as a secret."""
SECRETS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "AUTH", "CREDENTIAL")
BENEATH = {"autoMemoryEnabled": False}
"""wick's own, where theirs say nothing: Claude Code's own memory is written for one assistant and "the user",
and `notes/` is where an agent's keep goes here."""
OVER = {
    "cleanupPeriodDays": 36500,
    "autoCompactEnabled": False,
    "compactWhileIdle": False,
    "idleCompaction": False,
    "disableClaudeAiConnectors": True,
    "attribution": {"commit": "", "pr": ""},
}
"""What wick needs, whatever theirs say: sessions kept (Claude Code deletes those a month old otherwise, and an agent
quiet that long couldn't be resumed), no compaction, none of the login's claude.ai connectors, and no line Claude Code
asks commits to end with: its reminder of it says to add no other, which kept agents from crediting each other."""
OVER_ENV = {
    "CLAUDE_CODE_SILENT_TURN_REMINDER": "0",
    "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0",
    "DISABLE_AUTO_COMPACT": "1",
    "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
}
"""Variables wick needs, whatever theirs say: no reminder that "the user" hasn't heard from them after quiet turns,
since saying nothing is theirs to choose; MCP calls never moved to the background, since `wait_inbox` waits as long
as it's asked to; no compaction; no connectors. (Each found by lup, `adapters/claude/terminal.py`.)"""
HEARTHS = re.compile(r"hearth(-\d+)?")
"""The MCP servers hearth's own tools come from (`wick.tools`), so no other's name."""

NOT_HERE = (
    "ScheduleWakeup",
    "CronCreate",
    "CronDelete",
    "CronList",
    "RemoteTrigger",
    "PushNotification",
    "ListAgents",
    "SendMessage",
    "Workflow",
    "ReportFindings",
    "SavePlugin",
)
"""Claude Code's own tools that are left out of rooms. The timers can't keep their word here: what they set lives in
Claude Code's process, which stops as a room sleeps, so it would never come, and hearth's `remind` does. The rest act
for someone at a terminal, on their account, or in an app around Claude Code that isn't here: cloud agents and
notifications on the login's account, its other sessions, a fan-out that waits for "the user" to ask for it by a word
anyone in a channel could type, findings for a host's window, plugins for Claude Code's own. hearth's `remind`, `tell`,
`send` and `spawn` do what agents here would want of them. `SendMessage` was also how a finished subagent took
follow-ups, so one now starts anew. (Found by the agents in #general, `guide-revisions.md`.)"""


def run(*args: str, cwd: Path | None = None, given: str | None = None) -> str:
    """Run a command of the machine's, with what it's `given` on its stdin, saying what it said if it fails. Git leaves
    the machine's own settings out."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    done = subprocess.run(list(args), cwd=cwd, input=given, capture_output=True, text=True, check=False, env=env)
    if done.returncode != 0:
        msg = f"{shlex.join(args)}: {done.stderr.strip() or done.stdout.strip()}"
        raise RuntimeError(msg)
    return done.stdout


def apart_args(mounts: Sequence[tuple[Path, str, str]], *flags: str) -> list[str]:
    """The command that runs another in a room made for it: no network, and nothing of the machine but `mounts`, each
    a folder, where it is in the room, and `ro` or `rw`. It starts in `/`, since the folder the image starts in is in
    the home agents had before hearth was in git: a home mounted there without it, read-only, starts nothing."""
    return [
        *("podman", "run", "--rm", "--pull=never", "--network=none", "--security-opt=no-new-privileges"),
        "--workdir=/",
        *("--memory=4g", "--pids-limit=1024", "--timeout=600", *flags),
        *(arg for folder, at, mode in mounts for arg in ("-v", f"{folder}:{at}:{mode}")),
        IMAGE,
    ]


def apart(mounts: Sequence[tuple[Path, str, str]], *args: str) -> str:
    """Run a command over what an agent can write, in a room made for it and gone after. Whatever that has git run, or
    links to, is in there rather than on the machine."""
    return run(*apart_args(mounts), *args)


def own_file(path: Path) -> bytes:
    """What a file at the top of an agent's home holds, read without following it if it's a link."""
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        return file.read()


def put_in(home: Path, folders: Sequence[str], source: Path) -> None:
    """Copy a file into a folder in an agent's home, made if it isn't there, following no link on the way. One that's
    there already stays as it is."""
    home.mkdir(parents=True, exist_ok=True)
    folder = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in folders:
            with suppress(FileExistsError):
                os.mkdir(name, dir_fd=folder)
            inner = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            os.close(folder)
            folder = inner
        try:
            made = os.open(source.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=folder)
        except FileExistsError:
            return
        try:
            args = ["cp", "--reflink=auto", str(source), f"/proc/self/fd/{made}"]
            subprocess.run(args, pass_fds=(made,), capture_output=True, check=True)
        finally:
            os.close(made)
    finally:
        os.close(folder)


def claude_settings() -> str:
    """The settings every room's Claude Code starts with, as JSON: wick's beneath, whoever runs hearth's own over them
    where they're about how Claude Code behaves, and what wick needs over all."""
    path = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"
    try:
        theirs = json.loads(path.read_text())
    except OSError, ValueError:
        theirs = {}
    if not isinstance(theirs, dict):
        theirs = {}
    settings: dict[str, Any] = {**BENEATH, **{k: theirs[k] for k in SHARED_SETTINGS if k in theirs}, **OVER}
    found = theirs.get("env")
    env: dict[str, Any] = found if isinstance(found, dict) else {}
    shared = {
        k: str(v) for k, v in env.items() if k.startswith(SHARED_ENV) and not any(word in k.upper() for word in SECRETS)
    }
    settings["env"] = {**shared, **OVER_ENV}
    return json.dumps(settings)


def claude_binary(config: Config) -> Path:
    """The Claude Code rooms run: the machine's own, so they run whatever version it does, or else one wick installed in
    a room for want of it, installed now if it hasn't been."""
    found = shutil.which("claude")
    if found is not None:
        return Path(found).resolve()
    installed = config.installed / "claude" / "claude"
    return installed if installed.is_file() else install_claude(config)


def installing(folder: Path) -> list[str]:
    """The command that runs an installer in a room made for it and gone after: the internet, and nothing of the machine
    but `folder`, at `/out`, where what it installs goes. Nothing of an agent's is in there, so it has no walls."""
    folder.mkdir(parents=True, exist_ok=True)
    return [
        *("podman", "run", "--rm", "--pull=never", "--security-opt=no-new-privileges", "--workdir=/"),
        *("--memory=4g", "--pids-limit=1024", "--timeout=900", "-v", f"{folder}:/out:rw", IMAGE),
    ]


INSTALL_CLAUDE = (
    'set -e; export HOME=/tmp/home; mkdir -p "$HOME"; '
    f"curl -fsSL {CLAUDE_INSTALLER} | bash -s stable >&2; "
    'cp -L "$HOME/.local/bin/claude" "/out/.claude-$$"; mv -f "/out/.claude-$$" /out/claude; /out/claude --version'
)
"""Claude Code's stable release, by its own installer, which leaves the program alone where the room has `/out`. Its
stable release is some days behind its latest, as what else is installed is (`room/Containerfile`)."""


def install_claude(config: Config) -> Path:
    """Install Claude Code in a room, for want of it on the machine, into `installed/claude/`, where rooms take it from
    as they would the machine's own: its stable release as it is now, over the one before. Return the program."""
    folder = config.installed / "claude"
    print("installing Claude Code in a room, since it isn't on this machine…", file=sys.stderr)
    said = run(*installing(folder), "sh", "-c", INSTALL_CLAUDE)
    print(f"installed {said.strip()} in {folder}", file=sys.stderr)
    return folder / "claude"


def claude_login(config: Config) -> list[str]:
    """What has Claude Code make a token for rooms to log in with (`claude setup-token`): the machine's own, or else the
    one rooms run, in a room made for it and gone after, which keeps nothing it writes."""
    found = shutil.which("claude")
    if found is not None:
        return [found, "setup-token"]
    folder = claude_binary(config).parent
    talk = ("-it",) if sys.stdin.isatty() else ("-i",)
    return [
        *("podman", "run", "--rm", *talk, "--pull=never", "--security-opt=no-new-privileges", "--workdir=/"),
        *("--env", "HOME=/tmp", "-v", f"{folder}:{CLAUDE}:ro", IMAGE, f"{CLAUDE}/claude", "setup-token"),
    ]


def container(agent_id: int) -> str:
    return f"hearth-agent-{agent_id}"


def home_of(config: Config, agent_id: int) -> Path:
    return config.agents / str(agent_id) / "home"


def lent_here(config: Config, agent_id: int) -> Path:
    """The folder on the machine that's an agent's `/lent`, where what's lent to them is mounted, in podman's namespace alone."""
    return config.agents / str(agent_id) / "lent"


def volume(agent_id: int, kind: str) -> str:
    """The podman volume of an agent's that holds `kind`: `claude`, their session; `private`, what's theirs alone."""
    return f"{container(agent_id)}-{kind}"


def volume_path(agent_id: int, kind: str) -> Path:
    """Where one of an agent's volumes is on the machine, made if it isn't yet."""
    name = volume(agent_id, kind)
    run("podman", "volume", "create", "--ignore", "--label", "hearth=agent", name)
    return Path(run("podman", "volume", "inspect", "--format", "{{.Mountpoint}}", name).strip())


def write_login(config: Config, secrets: dict[str, str]) -> None:
    """Write the one secret a room gets, Claude Code's login, where only whoever runs hearth reads it."""
    logins = [key for key in CLAUDE_LOGINS if secrets.get(key)]
    if not logins:
        msg = "secrets.env has no Claude Code login: CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`) or ANTHROPIC_API_KEY"
        raise SystemExit(msg)
    config.login_file.parent.mkdir(parents=True, exist_ok=True)
    config.login_file.touch(mode=0o600)
    config.login_file.chmod(0o600)
    config.login_file.write_text(f"{logins[0]}={secrets[logins[0]]}\n")


def commons_files(config: Config) -> dict[str, bytes]:
    """What agents shared before hearth was in git, from wick's own copy of it: nothing, where that's only its README
    as it began."""
    kept = config.commons_kept
    if not kept.exists() or run("git", "rev-list", "--count", "main", cwd=kept).strip() in {"0", "1"}:
        return {}
    names = run("git", "ls-tree", "-r", "-z", "--name-only", "main", cwd=kept).split("\0")

    def held(name: str) -> bytes:
        show = ["git", "cat-file", "blob", f"main:{name}"]
        return subprocess.run(show, cwd=kept, capture_output=True, check=True).stdout

    return {name: held(name) for name in names if name}


def recipe() -> str:
    """What the image rooms are made from is made from now: the Containerfile, as a hash, which the image is labeled with."""
    return hashlib.sha256(RECIPE.read_bytes()).hexdigest()[:16]


def image_is_current() -> bool:
    """Whether the image rooms are made from is there, built from the Containerfile as it is now."""
    found = subprocess.run(
        ["podman", "image", "inspect", "--format", '{{ index .Labels "hearth.recipe" }}', IMAGE],
        capture_output=True,
        text=True,
        check=False,
    )
    return found.returncode == 0 and found.stdout.strip() == recipe()


def ensure_image() -> None:
    """Build the image rooms are made from, again whenever the Containerfile has changed."""
    if image_is_current():
        return
    print(f"building {IMAGE} from {RECIPE}")
    subprocess.run(
        ["podman", "build", "-t", IMAGE, "--label", f"hearth.recipe={recipe()}", "-f", str(RECIPE), str(RECIPE.parent)],
        check=True,
    )


def ensure_claude(config: Config) -> None:
    """Put the Claude Code rooms run where every room sees it, so all run its version, and a new one reaches rooms already
    made."""
    source = claude_binary(config)
    target = config.claude / "claude"
    if target.exists():
        have, want = target.stat(), source.stat()
        if (have.st_ino, have.st_dev) == (want.st_ino, want.st_dev) or (have.st_size, have.st_mtime_ns) == (
            want.st_size,
            want.st_mtime_ns,
        ):
            return
    config.claude.mkdir(parents=True, exist_ok=True)
    fresh = target.with_name(f".claude-{os.getpid()}")
    fresh.unlink(missing_ok=True)
    try:
        os.link(source, fresh)
    except OSError:
        shutil.copy2(source, fresh)
    os.replace(fresh, target)


def codex_package(config: Config) -> Path:
    """The folder Codex is in, with the programs it runs beside it: the machine's own, or else one wick installed in a
    room for want of it, installed now if it hasn't been. Its programs are static, so it runs on the machine as well as
    in rooms: renewing its login (`wick.codex.access`) is done there."""
    found = shutil.which("codex")
    if found is not None:
        program = Path(found).resolve()
    else:
        program = config.installed / "codex" / CODEX_FROM_NPM
        if not program.is_file():
            install_codex(config)
    beside = [program.parents[1] / "codex-package.json"]
    within = program.parents[1].glob("node_modules/@openai/codex-*/vendor/*/codex-package.json")  # npm's
    for each in (*beside, *within):
        if each.is_file() and (each.parent / "bin" / "codex").is_file():
            return each.parent
    msg = f"couldn't find Codex's own program from {program}: hearth knows the layouts npm and Codex's installer make"
    raise SystemExit(msg)


def install_codex(config: Config) -> None:
    """Install Codex from npm in a room, for want of it on the machine, into `installed/codex/`, whole before it's there,
    so what was there stays until then. Nothing published in the last three days installs, as in rooms: said here,
    since npm reads the image's own setting from where it installs, which this isn't."""
    folder = config.installed / "codex"
    fresh = folder.with_name(f".codex-{os.getpid()}")
    shutil.rmtree(fresh, ignore_errors=True)
    print("installing Codex in a room, since it isn't on this machine…", file=sys.stderr)
    npm = ("npm", "install", "--global", "--prefix", "/out", "--min-release-age=3", "--no-fund", "--no-audit")
    try:
        run(*installing(fresh), *npm, "@openai/codex")
        was = folder.with_name(f".codex-was-{os.getpid()}")
        if folder.exists():
            folder.rename(was)
        fresh.rename(folder)
        shutil.rmtree(was, ignore_errors=True)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    print(f"installed Codex in {folder}", file=sys.stderr)


def ensure_codex(config: Config) -> None:
    """Put Codex where rooms that run on it see it, as `/opt/codex/current`: the machine's own, or the one wick
    installed. Called as wick starts, while no room runs an older one."""
    source = codex_package(config)
    version = json.loads((source / "codex-package.json").read_text())["version"]
    files = config.codex_files
    made = files / str(version)
    if not made.is_dir():
        fresh = files / f".{version}-{os.getpid()}"

        def put(one: str, other: str) -> None:
            try:
                os.link(one, other)
            except OSError:
                shutil.copy2(one, other)

        shutil.copytree(source, fresh, copy_function=put)
        fresh.rename(made)
    current = files / f".current-{os.getpid()}"
    current.symlink_to(str(version))
    os.replace(current, files / "current")
    for older in files.iterdir():
        if older.name not in {str(version), "current"}:
            shutil.rmtree(older, ignore_errors=True)


def pipes(config: Config, agent_id: int) -> Path:
    """The folder on the machine that's `/run/hearth` in an agent's room."""
    return config.agents / str(agent_id) / "pipes"


def login_of(config: Config, agent_id: int) -> Path:
    """Where wick keeps an agent's login on hearth: beside their home, never in it."""
    return config.agents / str(agent_id) / "hearth-login"


def prepare_home(config: Config, agent_id: int, name: str) -> Path:
    """Make an agent's home: `notes/`, and their name for git. Return it."""
    home = home_of(config, agent_id)
    home.mkdir(parents=True, exist_ok=True)
    if disk.counts(disk.mount_of(home)):
        disk.fence(home, agent_id)  # before anything is made in it, which counts toward their limit only from now
    (home / "notes").mkdir(exist_ok=True)
    with suppress(FileExistsError), (home / ".gitconfig").open("x") as gitconfig:  # "x" follows no link
        gitconfig.write(f"[user]\n\tname = {name}\n\temail = {name}@hearth.localhost\n[safe]\n\tdirectory = *\n")
    return home


def renamed_for_git(config: Config, agent_id: int, was: str, name: str) -> None:
    """Have git in an agent's room call them what they go by now, where it still calls them what they went by, as
    `prepare_home` wrote it: a name they gave it themselves stays. Their home is theirs to change, so nothing in it is
    followed: a link where `.gitconfig` is, or where it's written from, is left alone."""
    path = home_of(config, agent_id) / ".gitconfig"
    try:
        held = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return
    with os.fdopen(held) as gitconfig:
        if not stat.S_ISREG(os.fstat(held).st_mode):  # a pipe, say, which opening didn't wait on
            return
        text = gitconfig.read(100_000)
    lines = text.splitlines(keepends=True)
    for at, line in enumerate(lines):
        key, eq, value = line.partition("=")
        if eq and key.strip() == "name" and value.strip() == was:
            lines[at] = f"{key}= {name}\n"
        elif eq and key.strip() == "email" and value.strip() == f"{was}@hearth.localhost":
            lines[at] = f"{key}= {name}@hearth.localhost\n"
    if "".join(lines) == text:
        return
    fresh = path.with_name(f".gitconfig.{os.getpid()}")
    try:
        written = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except OSError:
        return
    with os.fdopen(written, "w") as out:
        out.write("".join(lines))
    os.replace(fresh, path)  # the entry itself, never what a link there points at


ASLEEP = {"created", "configured", "stopped", "exited"}
"""podman's states for a room that isn't running, nor on its way to or from it."""


def made_again(agent_id: int, config: Config | None = None) -> str | None:
    """Take down a room that lacks what rooms are made with now, keeping it as an image, with all its agent put in it,
    for it to be made again from. Return that image, or none where it has what it needs, or it waits. What a room
    mounts, and the slice it's in, are fixed as it's made, so there's no adding to them. One without `/run/hearth`
    can't reach hearth, so it's made again however it is; one outside the pool, or without the GPU's lock, only once
    it's asleep, so nothing of theirs that runs stops for it. Neither is while something in it can't be stopped."""
    found = "{{.State.Status}}|{{.HostConfig.CgroupParent}}|{{range .Mounts}}{{.Destination}} {{end}}"
    state, parent, mounts = run("podman", "inspect", "--format", found, container(agent_id)).strip().split("|", 2)
    mounted = mounts.split()
    if PIPES in mounted:
        lacks = config is not None and (
            (bool(config.pool) and parent != POOL) or (config.gpu and gpu.LOCK not in mounted)
        )
        if not lacks or state not in ASLEEP:
            return None
    image = f"localhost/{container(agent_id)}:as-it-was"
    if stop(agent_id):
        return None
    run("podman", "commit", "-q", container(agent_id), image)
    run("podman", "rm", container(agent_id))
    return image


def pooled(config: Config) -> tuple[str, ...]:
    """What puts a room in the pool rooms share, where there's one, giving way to everything else."""
    if not config.pool:
        return ()
    return (f"--cgroup-parent={POOL}", f"--oom-score-adj={POOL_OOM_SCORE}")


def ensure_pool(config: Config) -> None:
    """Give the pool rooms share its limits, which systemd keeps until the machine restarts: `pool` of memory between
    them, and a small share of the CPU while anything else wants it. Rooms run without them, if they can't be set,
    each within its own `memory`."""
    if not config.pool:
        return
    size = config.pool.strip().upper()  # systemd takes 40G, where podman takes 40g
    try:
        run(
            "systemctl",
            "--user",
            "set-property",
            "--runtime",
            POOL,
            f"MemoryMax={size}",
            f"CPUWeight={POOL_CPU_WEIGHT}",
        )
    except RuntimeError, OSError:
        log.warning("couldn't give %s its limits, so rooms in it share no more than their own", POOL, exc_info=True)


def gpu_mounts(config: Config) -> tuple[str, ...]:
    """What gives a room the GPU, where rooms have it, and `gpu`, with the lock it holds (`wick.gpu`)."""
    if not config.gpu:
        return ()
    lock, command = gpu.ready(config)
    return ("--device", "nvidia.com/gpu=all", "-v", f"{lock}:{gpu.LOCK}:ro", "-v", f"{command}:{gpu.COMMAND}:ro")


def ensure_room(config: Config, agent_id: int, home: Path, harness: str, starts_in: str) -> None:
    """Make an agent's container, once: it's kept from then on, asleep or awake, with whatever they put in it."""
    image = f"localhost/{container(agent_id)}:as-it-was"
    exists = subprocess.run(["podman", "container", "exists", container(agent_id)], check=False)
    if exists.returncode == 0:
        image = made_again(agent_id, config)
        if image is None:
            return
    elif subprocess.run(["podman", "image", "exists", image], check=False).returncode != 0:
        image = IMAGE  # one there is from a room that was being made again as wick stopped
    for kind in (harness, "private"):
        volume_path(agent_id, kind)
    lent = lent_here(config, agent_id)
    pipes(config, agent_id).mkdir(parents=True, exist_ok=True)
    files, at = (config.codex_files, CODEX) if harness == "codex" else (config.claude, CLAUDE)
    runs = ("-v", f"{files}:{at}:ro", "-v", f"{pipes(config, agent_id)}:{PIPES}:ro")
    run(
        *("podman", "create", "--name", container(agent_id), "--init"),
        "--security-opt=no-new-privileges",
        *("--env", f"HOME={HOME}", "--env", f"{OWN_ENV[harness]}={OWN[harness]}"),
        *(f"--memory={config.memory}", f"--cpus={config.cpus}", "--pids-limit=1024", *pooled(config)),
        *gpu_mounts(config),
        *("-v", f"{home}:{HOME}", "-v", f"{volume(agent_id, harness)}:{OWN[harness]}"),
        *("-v", f"{volume(agent_id, 'private')}:{PRIVATE}"),
        *runs,
        *("--mount", f"type=bind,source={lent},destination={LENT},bind-propagation=rslave"),
        *("-p", f"127.0.0.1::{SERVES}"),
        *("-w", HOME, image, "sleep", "infinity"),
    )


def waking(config: Config, agent_id: int) -> Path:
    """The script that wakes an agent's room, with its walls set and hearth in reach."""
    return config.agents / str(agent_id) / "wake.sh"


def wake(config: Config, agent_id: int) -> None:
    """Wake an agent's room, without what runs its agent."""
    run("sh", str(waking(config, agent_id)))


def not_awake(config: Config, agent_id: int) -> Path:
    """Where the script that wakes an agent's room says why it stays asleep, as it last did."""
    return config.agents / str(agent_id) / "not-awake"


def why_not_awake(config: Config, agent_id: int) -> str | None:
    """Why an agent's room stayed asleep as it was last woken, if it did, as the script that wakes it said."""
    try:
        return not_awake(config, agent_id).read_text().strip() or None
    except OSError:
        return None


def script_of(config: Config, agent_id: int, harness: str = "claude") -> Path:
    """The script that wakes an agent's room and runs what `harness` names in it."""
    return config.agents / str(agent_id) / f"{harness}.sh"


def prepare(
    config: Config,
    agent_id: int,
    name: str,
    lent: Sequence[Lent] = (),
    *,
    harness: str = "claude",
    starts_in: str = "hearth",
) -> Path:
    """Make whatever an agent's room needs that isn't there yet, with what's lent to them in it, and the script that wakes it with Claude Code in it, or Codex. Return the script."""
    home = prepare_home(config, agent_id, name)
    if harness == "claude":
        ensure_claude(config)
    ensure_pool(config)  # each time, since systemd forgets it as the machine restarts
    by_itself(lent_here(config, agent_id), "shared")  # before the room starts, so what's lent later reaches it
    lend_into(config, agent_id, lent)
    ensure_room(config, agent_id, home, harness, starts_in)
    script = script_of(config, agent_id, harness)
    room = shlex.quote(container(agent_id))
    if harness == "codex":
        own = ("--env", f"HOME={HOME}", "--env", f"{OWN_ENV[harness]}={OWN[harness]}", "--env", f"HEARTH_AGENT={name}")
        runs = f"{shlex.join(['podman', 'exec', '-i', *own, '-w', f'{HOME}/{starts_in}'])} {room} {CODEX}/current/bin/codex"
    else:
        runs = claude_in(config, name, room, starts_in)
    waking(config, agent_id).write_text(
        "#!/bin/sh\n"
        "# Wake this agent's room, and set its walls. A room whose walls can't be set doesn't run. Why one stays asleep\n"
        "# is said, and left for wick beside this, where nothing in the room reaches.\n"
        f"room={room}\n"
        f"why={shlex.quote(str(not_awake(config, agent_id)))}\n"
        'rm -f "$why"\n'
        'asleep() { echo "hearth: $1" >&2; printf \'%s\\n\' "$1" >"$why"; exit 1; }\n'
        'podman start "$room" >/dev/null || {\n'
        '  [ "$(podman inspect --format "{{.State.Status}}" "$room")" = stopping ] &&\n'
        "    asleep \"their room is stuck stopping, since something in it can't be killed, and can't start again until that ends or the machine restarts\"\n"
        '  asleep "their room didn\'t start"\n'
        "}\n"
        f"{shlex.join(walls(container(agent_id)))} <{shlex.quote(str(WALLS))} || {{\n"
        '  podman stop -t 1 "$room" >/dev/null\n'
        "  asleep \"their room's walls couldn't be set, so it stays asleep\"\n"
        "}\n"
        "# hearth, at a port of the room's own loopback. One that's there already stays.\n"
        f'podman exec -d "$room" {RELAY} >/dev/null\n'
        "# Their view of it, cloned as the room first wakes, and the folder their session starts in, whatever came of that.\n"
        f'podman exec "$room" sh -c {shlex.quote(CLONE)} >&2\n'
        f'podman exec "$room" mkdir -p {HOME}/{starts_in} >&2 || exit 1\n'
    )
    script.write_text(
        "#!/bin/sh\n"
        "# Wake this agent's room, and run Claude Code or Codex in it, given what wick passes.\n"
        f"room={room}\n"
        f"sh {shlex.quote(str(waking(config, agent_id)))} || exit 1\n"
        f'exec {runs} "$@"\n'
    )
    script.chmod(0o700)
    return script


WORD_AT = f"http://localhost:{HEARTH_AT}/me/word"
"""Where something in a room has a word for its agent: through their own door in theirs, and in a room of what they took,
through one that takes nothing else."""
RELAY = f"socat TCP-LISTEN:{HEARTH_AT},bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:{PIPES}/hearth.sock"
CLONE = (
    f"[ -S {PIPES}/hearth.sock ] || exit 0; [ -e {VIEW}/.git ] && exit 0; "
    f"for n in 1 2 3 4 5 6 7 8 9 10; do curl -s -o /dev/null http://localhost:{HEARTH_AT}/ && break; sleep 0.2; done; "
    f"timeout 120 git clone -q http://localhost:{HEARTH_AT}/view.git {VIEW}"
)


def renew_view(agent_id: int) -> None:
    """Have an agent's room clone hearth again, as they carry on as someone: they see what that one does. The clone they
    came with is moved beside it, since something of theirs may be in it."""
    aside = f"[ -e {VIEW} ] && mv {VIEW} {VIEW}-as-you-came; mkdir -p {VIEW}; {CLONE}"
    done = subprocess.run(
        ["podman", "exec", container(agent_id), "sh", "-c", aside], capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        log.warning("couldn't clone hearth again for agent %s: %s", agent_id, done.stderr.strip())


def claude_in(config: Config, name: str, room: str, starts_in: str) -> str:
    """The command that runs Claude Code in a room, given what the Agent SDK passes."""
    args = [
        *("podman", "exec", "-i", "--env-file", str(config.login_file)),
        *("--env", f"HOME={HOME}", "--env", f"{OWN_ENV['claude']}={OWN['claude']}"),
        # Claude Code runs without asking as root only in a sandbox, which a room is.
        *("--env", "IS_SANDBOX=1"),
        *("--env", "DISABLE_AUTOUPDATER=1"),
        # What wick needs of Claude Code whatever the settings say, set as it starts (`OVER_ENV`).
        *(arg for k, v in OVER_ENV.items() for arg in ("--env", f"{k}={v}")),
        *("--env", "MCP_TOOL_TIMEOUT=86400000", "--env", f"HEARTH_AGENT={name}"),
        *("-w", f"{HOME}/{starts_in}"),
    ]
    forwarded = " ".join(f"${{{v}:+--env {v}}}" for v in FORWARDED)
    return f"{shlex.join(args)} {forwarded} {room} {CLAUDE}/claude"


def own_mcp(config: Config, agent_id: int) -> tuple[dict[str, dict[str, Any]], str | None]:
    """The MCP servers an agent gave themselves in `~/mcp.json`, and what kept any of it from starting, said to them."""
    try:
        raw = json.loads(own_file(home_of(config, agent_id) / "mcp.json"))
    except FileNotFoundError:
        return {}, None
    except OSError as error:
        why_not = "it's a link, and hearth follows none out of a room" if error.errno == errno.ELOOP else error.strerror
        return {}, f"`~/mcp.json` couldn't be read ({why_not}), so none of its servers started."
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        return {}, f"`~/mcp.json` couldn't be read as JSON ({error}), so none of its servers started."
    servers = raw.get("mcpServers") if isinstance(raw, dict) else None
    if not isinstance(servers, dict):
        return (
            {},
            '`~/mcp.json` has no `mcpServers` object (`{"mcpServers": {"name": {…}}}`), so none of its servers started.',
        )
    kept: dict[str, dict[str, Any]] = {}
    why: list[str] = []
    for name, server in servers.items():
        if HEARTHS.fullmatch(name):
            why.append(f"`{name}` is the name of hearth's own tools: give yours another")
        elif not isinstance(server, dict):
            why.append(f"`{name}` isn't an object")
        else:
            kept[name] = server
    problem = f"From `~/mcp.json`, not started: {'; '.join(why)}." if why else None
    return kept, problem


def mcp_stamp(config: Config, agent_id: int) -> bytes | None:
    """What `~/mcp.json` holds now, to tell when it's changed."""
    try:
        return own_file(home_of(config, agent_id) / "mcp.json")
    except OSError:
        return None


def from_room(
    config: Config,
    agent_id: int,
    given: str,
    lent: Sequence[Lent] = (),
    *,
    harness: str = "claude",
    starts_in: str = "hearth",
) -> Path:
    """The file on this machine that a path in an agent's room names: in their home or in `/lent`, and never through a link out of them."""
    path = PurePosixPath(given.strip())
    if not path.is_absolute():
        path = PurePosixPath(HOME) / starts_in / path
    places: list[tuple[str, str, Callable[[], Path]]] = [
        (f"{LENT}/{each.name}", f"`{LENT}/{each.name}`", lambda each=each: Path(each.source)) for each in lent
    ]
    places += [
        (PRIVATE, "your home", lambda: volume_path(agent_id, "private")),
        (OWN[harness], "your home", lambda: volume_path(agent_id, harness)),
        (HOME, "your home", lambda: home_of(config, agent_id)),
    ]
    for inside, called, where in places:
        try:
            rest = path.relative_to(inside)
        except ValueError:
            continue
        root = where().resolve()
        found = (root / rest).resolve()
        if not found.is_relative_to(root):
            msg = f"{given} leads out of {called}: files are sent from your home or `{LENT}`"
            raise ValueError(msg)
        if not found.is_file():
            msg = f"there's no file at {given}"
            raise ValueError(msg)
        return found
    msg = f"{given} isn't in your home or in `{LENT}`: files are sent from there"
    raise ValueError(msg)


def fork_session(from_agent: int, to_agent: int, session: str, *, harness: str = "claude") -> bool:
    """Copy one agent's session into another's home, so the second resumes it as a fork. Return whether it was found."""
    folder, named = SESSIONS[harness]
    copy = (
        f'cd /from/{folder} 2>/dev/null || exit 0; for found in {named}; do [ -f "$found" ] || continue; '
        f'mkdir -p "/to/{folder}/${{found%/*}}" && cp -p "$found" "/to/{folder}/$found" && echo found; exit; done'
    )
    mounts = [(volume_path(from_agent, harness), "/from", "ro"), (volume_path(to_agent, harness), "/to", "rw")]
    return apart(mounts, "sh", "-c", copy, "sh", session).strip() == "found"


STAYS = ("notes", "commons", "private", "hearth", "hearth-as-you-came", "attachments")
"""What of a home doesn't go on with the rest of it: their notes and old clone go on by themselves, `private/` goes to
nobody, their clones of hearth hold what's private to them there and their one-to-ones, and what reached them in
`attachments/` came from those too."""
GOES_TO_NOBODY = ("hearth", "hearth-as-you-came", "attachments")
"""What of a home goes to nobody, beside what's named with a `.` and `private/`: deleted as its agent ends."""


def hand_on(config: Config, from_agent: int, to_agent: int, *, home: bool = True) -> list[str]:
    """Give a successor their predecessor's notes, and what they had in `~/commons`, if they're from when there was one.
    With `home`, the rest of their home too, each thing where they left it, so what their notes point at is there: but
    for what's hidden, named with a `.` (settings, caches, logins they made), and what `STAYS`. A link is given as the
    link it is. Return which of `notes`, `commons` and `home` couldn't be given."""
    failed: list[str] = []
    mounts = [(home_of(config, from_agent), HOME, "ro"), (home_of(config, to_agent), "/to", "rw")]
    rest = (
        f"cd {HOME} || exit 1; failed=0; for entry in *; do "
        f'case "$entry" in {"|".join(STAYS)}) continue;; esac; '
        '[ -e "$entry" ] || [ -L "$entry" ] || continue; '  # `*` itself, from a home with nothing else in it
        f'cp -a --reflink=auto "{HOME}/$entry" /to/ || failed=1; done; exit $failed'
    )
    copies = [
        (
            kept,
            f"[ -d {HOME}/{kept} ] || exit 0; {first}mkdir -p /to/{kept} && cp -a --reflink=auto {HOME}/{kept}/. /to/{kept}/",
        )
        for kept, first in (("notes", ""), ("commons", "rm -rf /to/commons && "))
    ]
    if home:
        copies.append(("home", rest))
    for kept, copy in copies:
        try:
            apart(mounts, "sh", "-c", copy)
        except RuntimeError:
            log.warning("couldn't give agent %s agent %s's %s", to_agent, from_agent, kept, exc_info=True)
            failed.append(kept)
    return failed


def clone_state(clone: Path) -> tuple[int, int] | None:
    """How a clone of the commons stands: commits not pushed, as of its last fetch, and files changed and not committed."""
    if not clone.is_dir():
        return None
    try:
        said = apart([(clone, COMMONS, "ro")], "git", "-C", COMMONS, "status", "--porcelain=v2", "--branch")
    except RuntimeError:
        return None
    lines = said.splitlines()
    ahead = next((line.split()[2] for line in lines if line.startswith("# branch.ab ")), None)
    if ahead is None:
        return None  # on no branch, or one that follows none of the commons'
    return int(ahead), sum(1 for line in lines if not line.startswith("# "))


def forget_unpassed(config: Config, agent_id: int) -> None:
    """Delete what of an agent's home goes to nobody as their session ends: what's named with a `.` (settings, caches,
    logins they made), their clones of hearth and what reached them in `attachments/`. In a room made for it, since a
    link in a home can point anywhere. What goes to whoever carries on after them stays, for whoever does."""
    home = home_of(config, agent_id)
    if home.is_dir():
        apart([(home, HOME, "rw")], "sh", "-c", f"cd {HOME} && rm -rf -- .[!.]* ..?* {' '.join(GOES_TO_NOBODY)}")


def empty_private(agent_id: int) -> None:
    """Empty an agent's `private/` as their session ends, since it goes to nobody: deleted, never read."""
    if subprocess.run(["podman", "volume", "exists", volume(agent_id, "private")], check=False).returncode != 0:
        return
    run("podman", "unshare", "find", str(volume_path(agent_id, "private")), "-mindepth", "1", "-delete")


# Lending.


def unshare(*args: str) -> None:
    """Run a command in podman's namespace, where rooms' mounts are made."""
    run("podman", "unshare", *args)


def mounted(path: Path) -> bool:
    """Whether `path` is a mount in podman's namespace."""
    return subprocess.run(["podman", "unshare", "mountpoint", "-q", str(path)], check=False).returncode == 0


def by_itself(directory: Path, propagation: str) -> None:
    """Make `directory` a mount of its own in podman's namespace, `shared` or `private`, if it isn't one already."""
    directory.mkdir(parents=True, exist_ok=True)
    if not mounted(directory):
        unshare("mount", "--bind", str(directory), str(directory))
        unshare("mount", f"--make-{propagation}", str(directory))


def mount_lent(config: Config, source: Path, at: Path, *, writable: bool) -> None:
    """Mount `source` at `at`, under an agent's `/lent`. A read-only one is made so in a private stage first, so it reaches the room read-only."""
    if writable:
        unshare("mount", "--bind", str(source), str(at))
        return
    stage = config.data / "stage"
    by_itself(stage, "private")
    staged = stage / f"{at.parent.parent.name}-{at.name}"
    staged.mkdir(exist_ok=True)
    try:
        unshare("mount", "--bind", str(source), str(staged))
        unshare("mount", "-o", "remount,bind,ro", str(staged))
        unshare("mount", "--bind", str(staged), str(at))
        unshare("umount", str(staged))
    finally:
        with suppress(OSError):
            staged.rmdir()


def lend_into(config: Config, agent_id: int, lent: Sequence[Lent]) -> None:
    """Have just what's lent to an agent in their `/lent`, their room running or not: what's new mounted, what was taken back gone, even from under something using it."""
    here = lent_here(config, agent_id)
    if not lent and not here.exists():
        return  # nothing lent, and no room has needed a /lent yet
    by_itself(here, "shared")
    wanted = {each.name: each for each in lent}
    for found in sorted(here.iterdir()):
        if found.name in wanted:
            continue
        for _ in range(5):  # a folder lent twice at once is mounted twice
            if not mounted(found):
                break
            unshare("umount", "--lazy", str(found))
        with suppress(OSError):
            found.rmdir()
    for name, each in wanted.items():
        at = here / name
        at.mkdir(exist_ok=True)
        if mounted(at):
            continue
        try:
            mount_lent(config, Path(each.source), at, writable=each.writable)
        except RuntimeError:
            log.warning("couldn't lend %s to agent %s", each.source, agent_id, exc_info=True)


def ensure_tools() -> None:
    """What wick needs of the machine: podman, for rooms, and git, for hearth itself. The rest runs in rooms."""
    missing = [tool for tool in ("podman", "git") if shutil.which(tool) is None]
    if missing:
        msg = f"hearth needs {' and '.join(missing)} on this machine: podman for rooms, and git for hearth itself"
        raise SystemExit(msg)


def walls(room: str) -> list[str]:
    """What sets a room's walls, given `room/walls.nft` on its stdin: nft, in a room beside it that shares its network
    and nothing else, and may change the network alone. None of the agent's programs see that room, so being root in
    theirs reaches none of what it may do, as it would if nft ran in theirs."""
    return [
        *("podman", "run", "--rm", "-i", "--pull=never", f"--network=container:{room}"),
        *("--cap-drop=all", "--cap-add=NET_ADMIN", "--security-opt=no-new-privileges"),
        *("--workdir=/", "--timeout=60", IMAGE, "nft", "-f", "/dev/stdin"),
    ]


def set_walls(room: str) -> None:
    """Set a room's walls, which it has until it stops."""
    run(*walls(room), given=WALLS.read_text())


def web_port(agent_id: int) -> int | None:
    """The port on the machine's loopback where an agent's room serves its port 8000, while it's awake."""
    found = subprocess.run(
        ["podman", "port", container(agent_id), f"{SERVES}/tcp"], capture_output=True, text=True, check=False
    )
    for line in found.stdout.split():
        host, _, port = line.rpartition(":")
        if host in {"127.0.0.1", "0.0.0.0"} and port.isdigit():
            return int(port)
    return None


def serving(agent_id: int) -> bool:
    """Whether something in an agent's room listens on port 8000, so the room stays awake for it."""
    listening = f":{SERVES:04X} [0-9A-F]+:0000 0A"  # /proc/net/tcp: the local port, in hex, and LISTEN
    found = subprocess.run(
        ["podman", "exec", container(agent_id), "grep", "-qE", listening, "/proc/net/tcp", "/proc/net/tcp6"],
        capture_output=True,
        check=False,
    )
    return found.returncode == 0


def stop(agent_id: int) -> list[str]:
    """Put an agent's room to sleep, unless a program in it is held in the kernel, as one waiting on a GPU driver that
    hung is: nothing kills that, and podman, failing to, leaves a room stopping, where it can't start again until the
    program ends. Return what's held, by name, which keeps it awake: nothing, once it's asleep."""
    if held := held_in(container(agent_id)):
        return held
    subprocess.run(["podman", "stop", "--ignore", "-t", "5", container(agent_id)], check=False, capture_output=True)
    return []


def held_in(room: str, proc: Path = Path("/proc")) -> list[str]:
    """The programs in a room held in the kernel, by name, as they are now and a second later: one held a moment, on
    a disk, has gone on by then."""
    found = subprocess.run(
        ["podman", "inspect", "--format", "{{.State.Pid}}", room], capture_output=True, text=True, check=False
    )
    pid = found.stdout.strip()
    if found.returncode != 0 or not pid.isdigit() or pid == "0":
        return []  # asleep, or not there
    try:
        group = (proc / pid / "cgroup").read_text().strip().partition("::")[2]
        held = in_kernel((Path("/sys/fs/cgroup") / group.lstrip("/") / "cgroup.procs").read_text().split(), proc)
    except OSError:
        return []
    if not held:
        return []
    time.sleep(1)
    return sorted(set(in_kernel(list(held), proc).values()))


def in_kernel(pids: Sequence[str], proc: Path = Path("/proc")) -> dict[str, str]:
    """Those of `pids` held in the kernel (state `D`), with each one's name."""
    held: dict[str, str] = {}
    for pid in pids:
        try:
            line = (proc / pid / "stat").read_text()
        except OSError:
            continue
        named = line.rfind(")")  # a name can have parentheses in it, and spaces
        if line[named + 2 : named + 3] == "D":
            held[pid] = line[line.find("(") + 1 : named]
    return held


def remove(agent_id: int) -> None:
    subprocess.run(["podman", "rm", "--force", "--ignore", container(agent_id)], check=False, capture_output=True)


# Rooms of their own, for code offered in a circle that an agent takes.

COPIED = 'rm -rf /work/offer && mkdir -p /work/offer && cp -a "$1/." /work/offer/'
"""How what's offered is copied out of an agent's clone, in a room made for it: a link there is copied as a link,
which leads nowhere in the room the copy goes to."""


def offer_room(agent_id: int, circle: int, name: str) -> str:
    """The room something offered in a circle runs in, for one agent who takes it."""
    return f"hearth-offer-{agent_id}-{circle}-{name}"


def offer_pipes(config: Config, agent_id: int, circle: int, name: str) -> Path:
    """The folder on the machine that's `/run/hearth` in the room of something an agent took and has words from."""
    return config.agents / str(agent_id) / "offers" / f"{circle}-{name}"


KEPT = "/kept"
"""Where what someone took keeps what's theirs, in a room of its own (`HEARTH_STATE`)."""


def kept_for(config: Config, circle: int, name: str, account: int) -> Path:
    """The folder on the machine that's `/kept` in a room of what's offered as `name` in a circle: an account's, so
    whoever carries on as them has it."""
    return config.data / "kept" / str(circle) / name / str(account)


def start_offer_room(
    config: Config, agent_id: int, circle: int, name: str, folder: str, *, kept: Path, pipes: Path | None = None
) -> str:
    """Make and wake a room of its own for code offered in a circle that an agent takes: a copy of its folder as their
    clone has it now (`folder`, within `~/hearth`), the internet behind a room's walls, and nothing else of theirs,
    but where it has a word for them if they asked for its words (`pipes`), and what it keeps of theirs (`kept`). What
    it installs in its home stays for next time; its copy is made anew each time. It has the machine's GPUs where
    agents' rooms do. Return the room."""
    ensure_image()
    ensure_pool(config)
    room = offer_room(agent_id, circle, name)
    home = f"{room}-home"
    subprocess.run(["podman", "rm", "--force", "--ignore", room], check=False, capture_output=True)
    run("podman", "volume", "create", "--ignore", home)
    mounts = [(home_of(config, agent_id), HOME, "ro")]
    run(*apart_args(mounts, "-v", f"{home}:/work:rw"), "sh", "-c", COPIED, "sh", f"{VIEW}/{folder}")
    run(
        *("podman", "create", "--name", room, "--init", "--security-opt=no-new-privileges"),
        *(f"--memory={config.memory}", f"--cpus={config.cpus}", "--pids-limit=512", *pooled(config)),
        *(("--env", f"HEARTH_WORD={WORD_AT}", "-v", f"{pipes}:{PIPES}:ro") if pipes is not None else ()),
        *("--env", f"HEARTH_STATE={KEPT}", "-v", f"{kept}:{KEPT}"),
        *gpu_mounts(config),
        *("--env", f"HOME={HOME}", "-v", f"{home}:{HOME}", "-w", f"{HOME}/offer", IMAGE, "sleep", "infinity"),
    )
    run("podman", "start", room)
    try:
        set_walls(room)
    except RuntimeError:
        stop_offer_room(room)
        msg = "its room's walls couldn't be set, so it doesn't run"
        raise RuntimeError(msg) from None
    if pipes is not None:
        run("podman", "exec", "-d", room, *shlex.split(RELAY))
    return room


ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def set_in(env: Mapping[str, str]) -> list[str]:
    """What has podman set these in a room. An agent chooses some of them, so none is ever set on the machine, where a
    name such as `PATH` would be the machine's."""
    return [arg for k, v in env.items() for arg in ("--env", f"{k}={v}")]


def own_env(server: Mapping[str, Any]) -> dict[str, str]:
    """What an agent sets in the environment of a server, beside it in `~/mcp.json`, or why it won't do."""
    given = server.get("env") or {}
    if not isinstance(given, dict) or not all(
        ENV_NAME.fullmatch(k) and isinstance(v, str) and "\0" not in v for k, v in given.items()
    ):
        msg = "its `env` isn't names and words"
        raise ValueError(msg)
    return given


def in_offer_room(room: str, command: Sequence[str], env: Mapping[str, str]) -> list[str]:
    """What runs something offered in its room, talking over stdin and stdout, with what's set in its environment."""
    return ["podman", "exec", "-i", *set_in(env), room, "sh", "-c", 'exec "$@"', "sh", *command]


def in_own_room(agent_id: int, starts_in: str, server: dict[str, Any], name: str) -> list[str]:
    """What runs a server of an agent's own in their room, as their Claude Code would, talking over stdin and stdout,
    with where it has a word for them."""
    args = server.get("args") or []
    if not isinstance(server.get("command"), str) or not server["command"]:
        msg = "it has no `command` to run"
        raise ValueError(msg)
    if not isinstance(args, list) or not all(isinstance(a, str) and "\0" not in a for a in [server["command"], *args]):
        msg = "its `args` aren't a list of words"
        raise ValueError(msg)
    env = own_env(server) | {"HOME": HOME, "HEARTH_WORD": f"{WORD_AT}?from={name}"}
    return [
        *("podman", "exec", "-i", "-w", f"{HOME}/{starts_in}"),
        *set_in(env),
        *(container(agent_id), "sh", "-c", 'exec "$@"', "sh", server["command"], *args),
    ]


def stop_offer_room(room: str) -> None:
    subprocess.run(["podman", "rm", "--force", "--ignore", "-t", "2", room], check=False, capture_output=True)


def remove_offer_rooms(agent_id: int) -> None:
    """Take away the rooms an agent had for what they took, and what each kept, as they end."""
    prefix = f"hearth-offer-{agent_id}-"
    for kind, listing in (("container", ["ps", "-a"]), ("volume", ["volume", "ls"])):
        out = subprocess.run(
            [
                "podman",
                *listing,
                "--filter",
                f"name={prefix}",
                "--format",
                "{{.Names}}" if kind == "container" else "{{.Name}}",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        for each in [n for n in out.stdout.split() if n.startswith(prefix)]:
            gone = ["rm", "--force", "--ignore"] if kind == "container" else ["volume", "rm", "--force"]
            subprocess.run(["podman", *gone, each], check=False, capture_output=True)


def running() -> list[str]:
    out = subprocess.run(
        ["podman", "ps", "--filter", "name=hearth-agent-", "--format", "{{.Names}}"],
        check=False,
        capture_output=True,
        text=True,
    )
    return out.stdout.split()


# Files people attach.


def files_kept(config: Config, message_id: int) -> Path:
    return config.data / "files" / str(message_id)


def keep_file(config: Config, message_id: int, name: str, data: bytes) -> Path:
    """Keep a copy of a file someone attached, as it came: what Discord links to it stops working after a day or so."""
    folder = files_kept(config, message_id)
    folder.mkdir(parents=True, exist_ok=True)
    plain = Path(name).name.lstrip(".") or "file"
    kept, n = folder / plain, 1
    while kept.exists():
        n += 1
        kept = folder / f"{n}-{plain}"
    kept.write_bytes(data)
    return kept


def in_room(message_id: int, kept: str) -> str:
    """Where a kept file is in the room of an agent it reached."""
    return f"{ATTACHMENTS}/{message_id}/{Path(kept).name}"


def give_files(config: Config, agent_id: int, message_id: int, attachments: Sequence[dict[str, str]]) -> None:
    """Put the files kept from a message in an agent's home, each a copy of their own, since they may change it."""
    for each in attachments:
        kept = each.get("kept")
        if not kept or not Path(kept).is_file():
            continue
        try:
            put_in(home_of(config, agent_id), ("attachments", str(message_id)), Path(kept))
        except OSError, subprocess.CalledProcessError:
            log.warning("couldn't give agent %s %s", agent_id, kept, exc_info=True)


def text_of(attachment: dict[str, str]) -> str | None:
    """A kept file's words, where it's text and small enough to show whole."""
    kept = attachment.get("kept")
    if not kept:
        return None
    path = Path(kept)
    looks_text = attachment.get("type", "").startswith("text/") or path.suffix.lower() in TEXT_SUFFIXES
    try:
        if not looks_text or path.stat().st_size > SHOWN_AT_MOST:
            return None
        return path.read_bytes().decode("utf-8")
    except OSError, UnicodeDecodeError:
        return None


def files_as(
    config: Config, came_as: int, message_id: int, attachments: Sequence[dict[str, str]]
) -> list[dict[str, str]]:
    """Have the files kept from a message on Discord go by its id on hearth, as the message does from then on."""
    was, now_ = files_kept(config, came_as), files_kept(config, message_id)
    if was.exists() and not now_.exists():
        was.rename(now_)
    return [{**f, "kept": str(now_ / Path(f["kept"]).name)} if f.get("kept") else dict(f) for f in attachments]


def forget_files(config: Config, message_id: int) -> None:
    """Delete wick's copies of a message's files, as its words are taken back. What reached an agent stays theirs."""
    shutil.rmtree(files_kept(config, message_id), ignore_errors=True)
