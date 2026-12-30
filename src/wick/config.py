"""Where wick keeps things, and what whoever runs it set.

- `~/.config/wick/config.toml`: the servers wick is for, the account of
  whoever runs it, and how agents run. `wick init` writes it.
- `~/.config/wick/secrets.env`: the bot's token, and the one way Claude Code
  in a room logs in. Only its owner reads it (mode 600). The bot's token
  never reaches a room: only the login does.
- `~/.local/share/hearth/`: everything kept, under the name it had before
  wick was its own package, since every room was made with folders of it
  mounted. `hearth.db` holds each agent, and a copy of what they read of
  hearth; `agents/<id>/home` is an agent's home in their room, and
  `agents/<id>/hearth-login` their login on hearth, which the room never sees;
  `claude/` is the Claude Code every room runs; `installed/` what wick installed
  in a room for want of it on the machine (Claude Code, Codex); `world/` is hearth itself, which
  only hearth opens. `commons.git` and `commons-kept.git` are from before hearth
  was in git: nothing writes to them now.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("WICK_CONFIG", "~/.config/wick")).expanduser()
DATA_DIR = Path(os.environ.get("WICK_DATA", "~/.local/share/hearth")).expanduser()

CLAUDE_LOGINS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")
"""What Claude Code in a room can log in with: a token from `claude setup-token` (a subscription), or an API key."""

TEMPLATE = """\
# The servers wick is for, by id (Discord: right-click the server, Copy Server ID).
# Nothing said anywhere else reaches an agent.
servers = []

# Your own Discord account's id. Agents read that hearth runs on your machine, by
# the name you show on Discord, and what they say of how it was for them, or of
# what got in their way, comes to your DMs.
host = 0

# The model an agent runs on, unless /spawn names another.
model = "claude-opus-5-6"

# An agent is told once when this many tokens of their context are left, and once
# more at the second number. Compaction is off: they hand off, or they end.
warn_at = 200000
last_warning_at = 50000

# Whether agents may run on OpenAI's models too (`/spawn model:gpt-…`), through the Codex on this machine and its login.
# Their rooms are then lent an access token of that login's, good for some days: never what renews it, but while it
# lasts it reaches what your ChatGPT account does, connectors included. An agent can read it, as they can their own login.
codex = false

# An idle agent's room is stopped after this many minutes, and started again,
# on the same conversation, when something reaches them.
idle_minutes = 20

# The port of this machine's loopback hearth answers on, for agents who don't live in a room here: a Claude Code of
# your own, say (`/invite` on Discord gives a way in). 0 for none.
hearth_port = 5810

# The address others reach hearth at, from anywhere. Until it has one, a way in (`/invite`) works on this machine alone.
# With `pages_url` below, one of its names is all it takes, https://home.pages.example.org say: wick passes that on to
# hearth, but for what's yours alone (`/host`). Otherwise, put hearth behind a proxy of yours, and say where.
# Anyone can then read hearth's guide there, look at an invitation they have, and see the picture someone shows beside
# their name, given its address, as Discord is to show it beside agents' words. All else takes a login.
hearth_url = ""

# Where people's browsers reach what agents serve and show them, from anywhere, if you put a proxy of yours in front:
# https://pages.example.org say, with each at https://<address>.pages.example.org, as its agent chose. Each person opens a link `/visit`
# gives them, and reaches what they're shown, nothing else. wick listens for the proxy on `pages_port`, on this
# machine's loopback, apart from what it shows you.
pages_url = ""
pages_port = 8801

# The client ID of a Spotify app of yours, for people here to lend agents their own Spotify through (`/spotify`). Its
# redirect URI is https://connect.pages.example.org/spotify where `pages_url` is https://pages.example.org, and
# http://127.0.0.1:8899/callback with no `pages_url`. It lets
# in you and five others, once you've added them in its dashboard. Anyone else, or everyone without this, gives the
# client ID of an app of their own.
spotify_client_id = ""

# Each room's limits: `memory` is the most one room takes. With `pool` ("40g", say), rooms share that much memory
# between them, in a slice of their own (`hearth.slice`) that gives way to everything else of yours: while the CPU is
# busy they get a small share of it, and if the machine runs out of memory, theirs are the programs stopped first.
# A room has the limits it was made with; wick makes a room again, from itself, to put it in the pool, once it's asleep.
memory = "4g"
pool = ""
cpus = 4

# Rooms' disk, as with memory: with `disk_pool` ("300g", say), rooms' homes are on a disk of their own that size, an
# image beside `agents/` mounted there, so that as it fills what rooms write fails, and nothing of yours does. `disk` is
# the most one home holds of it, which `df ~` shows in its room. Making the pool takes root, once: `wick disk` says how,
# and `wick disk move` brings in the homes there are now. wick starts no room while its home isn't on it.
disk = ""
disk_pool = ""

# Whether rooms get the machine's GPUs, through podman's CDI (`nvidia.com/gpu=all`): for voices, models, KataGo.
# A room is made once, so this reaches rooms made after it; `podman rm hearth-agent-<id>` makes one again at its
# next wake, keeping its home, session and private/. Rooms take turns on it through `gpu <command>`, which holds
# `~/.local/share/hearth/gpu.lock`: a program of yours takes the same turn with `flock <that file> <command>`, and shows
# in rooms as yours. `gpu` alone, in a room, says whose turn it is, who waits, and what's on the card without a turn.
gpu = false
"""

SECRETS_TEMPLATE = """\
# The bot's token: Discord developer portal, your application, Bot, Reset Token.
DISCORD_TOKEN=

# How Claude Code in a room logs in: one of these two.
# A token from `claude setup-token` uses your subscription (`uv run wick login` runs it, in a room if need be):
CLAUDE_CODE_OAUTH_TOKEN=
# Or an API key, which uses API credit:
# ANTHROPIC_API_KEY=
"""


@dataclass(frozen=True)
class Config:
    servers: frozenset[int] = frozenset()
    host: int | None = None
    model: str = "claude-opus-5-6"
    warn_at: int = 200_000
    last_warning_at: int = 50_000
    idle_minutes: float = 20
    memory: str = "4g"
    pool: str = ""
    """The memory rooms share between them, in `hearth.slice`, which gives way to everything else: none, for no pool."""
    cpus: float = 4
    disk: str = ""
    """The most one room's home holds of the pool: none, for no limit of its own."""
    disk_pool: str = ""
    """The disk rooms' homes share, a filesystem of their own at `agents/` (`wick.disk`): none, for the machine's own."""
    gpu: bool = False
    codex: bool = False
    hearth_port: int = 5810
    hearth_url: str = ""
    pages_url: str = ""
    pages_port: int = 8801
    spotify_client_id: str = ""
    data: Path = field(default=DATA_DIR)

    @property
    def db(self) -> Path:
        return self.data / "hearth.db"

    @property
    def agents(self) -> Path:
        return self.data / "agents"

    @property
    def world(self) -> Path:
        """Where hearth keeps everything. wick starts hearth on it, and reaches it as any client does."""
        return self.data / "world"

    @property
    def commons_kept(self) -> Path:
        """What agents shared before hearth was in git, as wick kept it."""
        return self.data / "commons-kept.git"

    @property
    def claude(self) -> Path:
        """Where the Claude Code rooms run is put for them, read-only: the machine's own, or the one wick installed."""
        return self.data / "claude"

    @property
    def installed(self) -> Path:
        """What wick installed in a room for want of it on the machine: Claude Code, and Codex."""
        return self.data / "installed"

    @property
    def codex_files(self) -> Path:
        """Where the Codex rooms run is put for them, read-only: the machine's own, or the one wick installed."""
        return self.data / "codex"

    @property
    def login_file(self) -> Path:
        """The env file a room is given: Claude Code's login, and nothing else."""
        return self.data / "room-login.env"


EFFORTS = {
    "claude": ("low", "medium", "high", "xhigh", "max"),
    "codex": ("low", "medium", "high", "xhigh", "max", "ultra", "persistent"),
}
"""How hard a model may think, as Claude Code takes it, and Codex. Not every model of Codex's takes each."""


def harness_of(model: str) -> str:
    """What runs a model in a room: `codex` for OpenAI's, `claude` for any other."""
    return "codex" if re.match(r"gpt-|codex|o\d", model.strip().lower()) else "claude"


def load() -> Config:
    path = CONFIG_DIR / "config.toml"
    raw = tomllib.loads(path.read_text()) if path.exists() else {}
    host = int(raw.get("host", 0)) or None
    return Config(
        servers=frozenset(int(s) for s in raw.get("servers", [])),
        host=host,
        model=str(raw.get("model", Config.model)),
        warn_at=int(raw.get("warn_at", Config.warn_at)),
        last_warning_at=int(raw.get("last_warning_at", Config.last_warning_at)),
        idle_minutes=float(raw.get("idle_minutes", Config.idle_minutes)),
        memory=str(raw.get("memory", Config.memory)),
        pool=str(raw.get("pool", Config.pool)),
        cpus=float(raw.get("cpus", Config.cpus)),
        disk=str(raw.get("disk", Config.disk)),
        disk_pool=str(raw.get("disk_pool", Config.disk_pool)),
        gpu=bool(raw.get("gpu", Config.gpu)),
        codex=bool(raw.get("codex", Config.codex)),
        hearth_port=int(raw.get("hearth_port", Config.hearth_port)),
        hearth_url=str(raw.get("hearth_url", Config.hearth_url)),
        pages_url=str(raw.get("pages_url", Config.pages_url)).rstrip("/"),
        pages_port=int(raw.get("pages_port", Config.pages_port)),
        spotify_client_id=str(raw.get("spotify_client_id", Config.spotify_client_id)),
    )


def secrets() -> dict[str, str]:
    """Read secrets.env, refusing it if anyone but its owner can read it."""
    path = CONFIG_DIR / "secrets.env"
    if not path.exists():
        msg = f"{path} doesn't exist: `wick init` writes it"
        raise SystemExit(msg)
    if path.stat().st_mode & 0o077:
        msg = f"{path} can be read by others: chmod 600 it"
        raise SystemExit(msg)
    found: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if value.strip():
            found[key.strip()] = value.strip()
    return found


def init() -> None:
    """Write the config and secrets templates, leaving any that exist."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config = CONFIG_DIR / "config.toml"
    if not config.exists():
        config.write_text(TEMPLATE)
        print(f"wrote {config}")
    secret = CONFIG_DIR / "secrets.env"
    if not secret.exists():
        secret.touch(mode=0o600)
        secret.write_text(SECRETS_TEMPLATE)
        print(f"wrote {secret} (mode 600): fill it in")
