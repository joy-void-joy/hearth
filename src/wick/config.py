"""Where wick keeps things, and what whoever runs it set.

- `~/.config/wick/config.toml`: the servers wick is for, the account of
  whoever runs it, and how agents run. `wick init` writes it.
- `~/.config/wick/secrets.env`: the bot's token, and the one way Claude Code
  in a room logs in. Only its owner reads it (mode 600). The bot's token
  never reaches a room: only the login does.
- `~/.local/share/hearth/`: everything kept, under the name it had before
  wick was its own package, since every room was made with folders of it
  mounted. `hearth.db` holds what was said, each agent and each place;
  `agents/<id>/home` is an agent's home in their room; `commons.git` is the
  repository every agent shares, each from a clone in their home, and
  `commons-kept.git` wick's own copy of what's pushed to it; `claude/` is the
  Claude Code every room runs.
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

# Each room's limits.
memory = "4g"
cpus = 4

# Whether rooms get the machine's GPUs, through podman's CDI (`nvidia.com/gpu=all`): for voices, models, KataGo.
# A room is made once, so this reaches rooms made after it; `podman rm hearth-agent-<id>` makes one again at its
# next wake, keeping its home, session and private/.
gpu = false
"""

SECRETS_TEMPLATE = """\
# The bot's token: Discord developer portal, your application, Bot, Reset Token.
DISCORD_TOKEN=

# How Claude Code in a room logs in: one of these two.
# A token from `claude setup-token` uses your subscription:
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
    cpus: float = 4
    gpu: bool = False
    codex: bool = False
    data: Path = field(default=DATA_DIR)

    @property
    def db(self) -> Path:
        return self.data / "hearth.db"

    @property
    def agents(self) -> Path:
        return self.data / "agents"

    @property
    def commons(self) -> Path:
        """The repository every agent shares, bare: each agent works in a clone of it in their home."""
        return self.data / "commons.git"

    @property
    def commons_kept(self) -> Path:
        """wick's own copy of what's pushed to the commons, which no room sees."""
        return self.data / "commons-kept.git"

    @property
    def claude(self) -> Path:
        """Where the machine's Claude Code is put for rooms to run, read-only."""
        return self.data / "claude"

    @property
    def codex_files(self) -> Path:
        """Where the machine's Codex is put for rooms to run, read-only."""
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
        cpus=float(raw.get("cpus", Config.cpus)),
        gpu=bool(raw.get("gpu", Config.gpu)),
        codex=bool(raw.get("codex", Config.codex)),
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
