"""`wick`: set it up, check a room, run it, and see who's here.

- `wick init`: write `~/.config/wick/config.toml` and `secrets.env` to fill in.
- `wick login`: have Claude Code make a token for rooms to log in with, in a
  room if it isn't on this machine; `wick login codex` logs Codex in.
- `wick install`: install what rooms run that this machine doesn't have, Claude
  Code and Codex, in a room: again, if wick installed them before, which is how
  they're updated.
- `wick check`: start one room and ask Claude Code in it to say hello, to see
  the login and the room work, without Discord. `wick check gpt-…` asks Codex.
- `wick serve`: connect the bot and carry on every agent, until stopped, with
  what they serve at `http://<address>.localhost` (`wick.web`). It starts hearth
  too, if nothing runs it yet: `hearth serve` runs it by itself.
- `wick reload`: have the `wick serve` running start again, with the code as
  it is now, once the turns running have ended: it starts none meanwhile, and
  what would start one waits, as it would while wick is away.
- `wick agents`: every agent, their state, and where their words go.
- `wick lend`, `wick unlend`, `wick lent`: lend a folder of yours to
  agents' rooms, take it back, and see what's lent.
- `wick disk`: how rooms' disk stands, and how to give their homes one of
  their own (`wick.disk`); `wick disk move` brings their homes onto it.
- `wick offer`, `wick unoffer`, `wick offered`: offer an MCP server of yours
  in a circle on hearth, which runs on your machine for each agent who takes
  it, take it back, and see what's offered.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from wick import config as configuration
from wick import disk, guide, hearth, lending, offering, room
from wick.store import Store

if TYPE_CHECKING:
    from wick.hub import Hub


def main() -> None:
    parser = argparse.ArgumentParser(prog="wick")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="write the config and secrets to fill in")
    logging_in = commands.add_parser(
        "login", help="have Claude Code make a token for rooms (`claude setup-token`), or log Codex in"
    )
    logging_in.add_argument("what", nargs="?", choices=["claude", "codex"], default="claude")
    commands.add_parser(
        "install", help="install Claude Code and Codex in a room, where this machine has neither: again, to update them"
    )
    checking = commands.add_parser("check", help="start one room, and have Claude Code in it say hello, or Codex")
    checking.add_argument("model", nargs="?", help="the model to ask: config.toml's unless you say")
    serving = commands.add_parser("serve", help="connect the bot and carry on every agent")
    serving.add_argument(
        "-v", "--verbose", action="store_true", help="say what each room's Claude Code writes to stderr"
    )
    reloading = commands.add_parser(
        "reload", help="have the wick serve running start again, once the turns running now have ended"
    )
    reloading.add_argument(
        "--within",
        type=float,
        default=RELOAD_WITHIN / 60,
        metavar="MINUTES",
        help="how long to wait for them at most, cutting off what's still running then (default %(default)g)",
    )
    reloading.add_argument("--now", action="store_true", help="start again now, cutting off what's running")
    commands.add_parser("agents", help="every agent, their state, and where their words go")
    lend = commands.add_parser("lend", help="lend a folder of yours to agents' rooms, at /lent/<name>")
    lend.add_argument("folder", type=Path)
    lend.add_argument("agents", nargs="*", help="the agents, by name")
    lend.add_argument("--everyone", action="store_true", help="every agent, those to come included")
    lend.add_argument("--write", action="store_true", help="let them change it: it's read-only otherwise")
    lend.add_argument("--as", dest="called", help="its name in /lent: the folder's own otherwise")
    unlend = commands.add_parser("unlend", help="take back a folder lent to agents")
    unlend.add_argument("name", help="its name in /lent")
    unlend.add_argument("agents", nargs="*", help="the agents, by name")
    unlend.add_argument("--everyone", action="store_true", help="what was lent to every agent")
    commands.add_parser("lent", help="what's lent, and to whom")
    disking = commands.add_parser("disk", help="how rooms' disk stands, and how to give their homes one of their own")
    disking.add_argument("move", nargs="?", choices=["move"], help="bring in the homes from before the pool")
    offer = commands.add_parser(
        "offer",
        help="offer an MCP server in a circle on hearth, run on your machine, outside rooms, for each who takes it",
        usage="wick offer NAME --in CIRCLE [--about TEXT] [--on] -- COMMAND ...",
    )
    offer.add_argument("name", help="what it's called there, and in their ~/mcp.json")
    where = "the circle: its name, its id, or @name for your one-to-one with someone"
    offer.add_argument("--in", dest="where", required=True, help=where)
    offer.add_argument("--about", default="", help="what it is, for whoever sees it offered")
    offer.add_argument(
        "--on", action="store_true", help="on for whoever sees it, without their taking it: they can turn it off"
    )
    unoffer = commands.add_parser("unoffer", help="take back an MCP server you offered in a circle")
    unoffer.add_argument("name")
    unoffer.add_argument("--in", dest="where", required=True, help=where)
    commands.add_parser("offered", help="what's offered wherever you see what's made, and what starts yours")
    feedback = commands.add_parser("feedback", help="what agents told you that's still open: answer it in your DMs")
    feedback.add_argument("--close", type=int, metavar="N", help="close it without words: the agent is told so")
    feedback.add_argument(
        "--close-before", type=int, metavar="N", help="the same, for one from before hearth kept these"
    )
    argv = sys.argv[1:]
    command: list[str] = []
    if argv[:1] == ["offer"] and "--" in argv:
        at = argv.index("--")
        argv, command = argv[:at], argv[at + 1 :]
    args = parser.parse_args(argv)
    match args.command:
        case "init":
            configuration.init()
        case "login":
            log_in(args.what)
        case "install":
            install()
        case "check":
            asyncio.run(check(args.model))
        case "serve":
            serve(verbose=args.verbose)
        case "reload":
            reload(0 if args.now else args.within * 60)
        case "agents":
            agents()
        case "feedback":
            asyncio.run(feedback_on(args.close, args.close_before))
        case "offer" | "unoffer" | "offered":
            asyncio.run(offering_from_here(args, command))
        case "disk":
            on_disk(move=args.move == "move")
        case "lend" | "unlend" | "lent":
            config = configuration.load()
            store = Store(config.db)
            try:
                if args.command == "lend":
                    said = lending.lend(
                        config,
                        store,
                        args.folder,
                        args.agents,
                        everyone=args.everyone,
                        writable=args.write,
                        called=args.called,
                    )
                elif args.command == "unlend":
                    said = lending.unlend(config, store, args.name, args.agents, everyone=args.everyone)
                else:
                    said = lending.listed(store)
            except ValueError as refused:
                sys.exit(f"wick: {refused}")
            print(said)


def any_serving(proc: Path = Path("/proc")) -> bool:
    """Whether a `wick serve` runs here, whether or not it left a `wick.pid`, as one from before it did wouldn't."""
    for each in proc.glob("[0-9]*/cmdline"):
        with contextlib.suppress(OSError):
            running = each.read_bytes().split(b"\0")
            if b"serve" in running and any(part.endswith(b"/wick") or part == b"wick" for part in running):
                return True
    return False


def on_disk(*, move: bool) -> None:
    """Say how rooms' disk stands, or bring in the homes from before their pool."""
    config = configuration.load()
    store = Store(config.db)
    living = {agent.id: agent.name for agent in store.agents(living=True)}
    if move:
        print(disk.move(config, set(living), wick_running=any_serving()))
    else:
        print(disk.report(config, living))


def ready(harness: str = "claude") -> tuple[configuration.Config, dict[str, str]]:
    """What wick needs before any room starts, for agents on `harness`, and on Codex too if it's on: what it installs
    in a room for want of it on the machine, installed now rather than as someone's session starts."""
    config = configuration.load()
    secrets = configuration.secrets()
    if harness == "claude":
        room.write_login(config, secrets)
    disk.ready(config)
    room.ensure_tools()
    room.ensure_image()
    if harness == "claude":
        room.ensure_claude(config)
    if config.codex:
        room.ensure_codex(config)
    return config, secrets


def log_in(what: str) -> None:
    """Have Claude Code make a token for rooms, which it shows for secrets.env, or log Codex in, where it keeps its
    login (`~/.codex`), for wick to lend rooms from."""
    config = configuration.load()
    room.ensure_tools()
    room.ensure_image()
    if what == "codex":
        command = [str(room.codex_package(config) / "bin" / "codex"), "login"]
    else:
        command = room.claude_login(config)
        print("Claude Code will show a token: put it in secrets.env as CLAUDE_CODE_OAUTH_TOKEN.")
    sys.exit(subprocess.run(command, check=False).returncode)


def install() -> None:
    """Install Claude Code, and Codex if it's on, each in a room, where the machine hasn't its own: again, if wick has
    before, so rooms run what's newest. A Claude Code that's new reaches each room as its next session starts, and a
    Codex that's new once wick starts again, since rooms running on it run the one they began with."""
    config = configuration.load()
    room.ensure_tools()
    room.ensure_image()
    wanted = [("claude", room.install_claude)] + ([("codex", room.install_codex)] if config.codex else [])
    for name, put in wanted:
        found = shutil.which(name)
        if found:
            print(f"rooms run this machine's own {name}, {found}, which updates as it does")
        else:
            put(config)


async def check(model: str | None) -> None:
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

    from wick.codex import hello

    model = model or configuration.load().model
    harness = configuration.harness_of(model)
    config, _ = ready(harness)
    room.remove(0)  # a room made fresh, so the check is of rooms as wick makes them now
    if harness == "codex":
        if not config.codex:
            sys.exit(f"{model} runs on Codex, which `codex = true` in config.toml turns on")
        print(f"starting a room on {model}…")
        try:
            print(await hello(config, model))
        finally:
            room.stop(0)
        return
    script = room.prepare(config, 0, "check")
    options = ClaudeAgentOptions(
        cli_path=str(script),
        cwd=str(room.home_of(config, 0)),
        model=model,
        system_prompt=guide.base(model),  # as an agent's session starts, in place of Claude Code's own
        permission_mode="bypassPermissions",
        setting_sources=[],
        strict_mcp_config=True,
        settings=room.claude_settings(),
        disallowed_tools=list(room.NOT_HERE),
        max_turns=2,
    )
    print(f"starting a room on {model}…")
    try:
        async for message in query(
            prompt="Say hello in one short sentence, and say which model you are.", options=options
        ):
            if isinstance(message, ResultMessage):
                print(f"{'error: ' if message.is_error else ''}{message.result}")
                print(f"(session {message.session_id}, ${message.total_cost_usd or 0:.4f})")
    finally:
        room.stop(0)


def serve(*, verbose: bool) -> None:
    from wick.bot import Bot

    config, secrets = ready()
    if not config.servers:
        sys.exit("config.toml names no server: wick is for none yet")
    token = secrets.get("DISCORD_TOKEN")
    if not token:
        sys.exit("secrets.env has no DISCORD_TOKEN")
    config.data.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(config.data / "hearth.log")],
    )
    if verbose:
        logging.getLogger("wick.agent").setLevel(logging.DEBUG)
    logging.getLogger("discord").setLevel(logging.WARNING)

    again = False

    async def run() -> None:
        from wick.web import Visitors, Web

        running = hearth.running(
            config.world,
            port=config.hearth_port,
            url=config.hearth_url,
            pages=config.pages_url,
            kept=config.data / "hearth-started.json",
        )
        async with running as socket:
            login = await hearth.login_of_wick(config.world, configuration.CONFIG_DIR / "hearth-login")
            async with Bot(config, Store(config.db), hearth.Hearth(socket, login)) as bot:
                seen, visitors = Web(bot.hub), Visitors(bot.hub)
                await seen.start()
                if config.pages_url:
                    await visitors.start()
                asked: list[asyncio.Task[None]] = []

                async def start_again() -> None:
                    """As `wick reload` asks: once the turns running have ended, stop, to start again as wick is now."""
                    nonlocal again
                    if bot.hub.draining:
                        await bot.hub.drain(asked_within(config))  # waits as long as this says, from now
                        return
                    within = asked_within(config)
                    logging.getLogger("wick").info(
                        "starting again once the turns running have ended, in %.0fs at most", within
                    )
                    left = await bot.hub.drain(within)
                    if left:
                        logging.getLogger("wick").warning("starting again, cutting off %s", ", ".join(left))
                    again = True
                    await bot.close()

                asyncio.get_running_loop().add_signal_handler(
                    signal.SIGUSR1, lambda: asked.append(asyncio.create_task(start_again()))
                )
                try:
                    await bot.start(token)
                finally:
                    await bot.hub.stop()
                    await seen.stop()
                    await visitors.stop()

    pid = config.data / "wick.pid"
    pid.write_text(str(os.getpid()))
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())
    for name in room.running():
        print(f"stopping {name}")
    for agent in Store(config.db).agents(living=True):
        room.stop(agent.id)
    if again:
        print("starting again")
        logging.shutdown()
        os.execv(sys.executable, [sys.executable, *sys.argv])  # the same terminal, and the code as it is now
    pid.unlink(missing_ok=True)


RELOAD_WITHIN = 30 * 60
"""How long `wick reload` has wick wait for the turns running to end, in seconds, unless it's told otherwise."""


def asked_within(config: configuration.Config) -> float:
    """How long `wick reload` asked wick to wait, as it left it beside wick's data."""
    try:
        return float(json.loads((config.data / "reload.json").read_text())["within"])
    except OSError, ValueError, KeyError, TypeError:
        return RELOAD_WITHIN


def serving(config: configuration.Config) -> int | None:
    """The `wick serve` running here, if one is, as `wick.pid` names it."""
    try:
        pid = int((config.data / "wick.pid").read_text())
        running = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError, ValueError:
        return None
    return pid if b"serve" in running and any(part.endswith(b"wick") for part in running) else None


def reload(within: float) -> None:
    """Ask the `wick serve` running to start again, once the turns running have ended, `within` seconds at most."""
    config = configuration.load()
    try:
        pid = int((config.data / "wick.pid").read_text())
        Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError, ValueError:
        sys.exit("wick: no wick serve is running here")
    if serving(config) != pid:
        sys.exit(f"wick: what wick.pid names ({pid}) isn't wick serve")
    (config.data / "reload.json").write_text(json.dumps({"within": within}))
    os.kill(pid, signal.SIGUSR1)
    if within:
        print(
            f"wick ({pid}) starts again once the turns running now have ended, in {within / 60:g} minutes at most: its "
            "terminal says whom it's waiting for. `wick reload --now` cuts that short."
        )
    else:
        print(f"wick ({pid}) starts again now.")


async def offering_from_here(args: argparse.Namespace, command: list[str]) -> None:
    """Offer something on hearth, take it back, or say what's offered, as whoever runs hearth, without Discord."""
    hub = await on_hearth("what's offered is kept there")
    try:
        if args.command == "offer":
            said = await offering.offer(hub, args.name, args.where, command, about=args.about, on=args.on)
        elif args.command == "unoffer":
            said = await offering.unoffer(hub, args.name, args.where)
        else:
            said = await offering.listed(hub)
    except ValueError as refused:
        sys.exit(f"wick: {refused}")
    finally:
        await hub.hearth.close()
    print(said)


async def on_hearth(why: str) -> Hub:
    """wick, as it reaches the hearth that runs here, without Discord: or an end, saying `why` it's needed."""
    from wick.hub import Hub

    config = configuration.load()
    hub = Hub(config, Store(config.db), None, None)  # type: ignore[arg-type]
    login = hearth.kept_secret(configuration.CONFIG_DIR / "hearth-login")
    socket = config.world / "hearth.sock"
    if login is None or not await hearth.answers(socket):
        sys.exit(f"wick: hearth isn't running here, and {why}: `wick serve` runs it")
    hub.hearth = hearth.Hearth(socket, login)
    await hub.hearth.start()
    return hub


async def feedback_on(close: int | None, close_before: int | None) -> None:
    """What agents told you that you haven't answered, as hearth keeps it, or close one, without Discord: answering is
    in your DMs. What wick kept before hearth did is listed after, as it was."""
    from wick.hub import Hub

    config = configuration.load()
    store = Store(config.db)
    hub = Hub(config, store, None, None)  # type: ignore[arg-type]
    if close_before is not None:
        try:
            print(hub.close_said(close_before))
        except ValueError as refused:
            sys.exit(f"wick: {refused}")
        return
    login = hearth.kept_secret(configuration.CONFIG_DIR / "hearth-login")
    socket = config.world / "hearth.sock"
    if login is None or not await hearth.answers(socket):
        sys.exit("wick: hearth isn't running here, and it keeps what's open: `wick serve` runs it")
    hub.hearth = hearth.Hearth(socket, login)
    try:
        await hub.hearth.start()
        if close is not None:
            try:
                print(await hub.close_told(close))
            except ValueError as refused:
                sys.exit(f"wick: {refused}")
            return
        host = await hub.host_runs()
        told = await hub.hearth.told_host(host) if host is not None else []
    finally:
        await hub.hearth.close()
    for each in told:
        first = each["text"].strip().splitlines()[0][:80] if each["text"].strip() else ""
        print(f"{each['id']:>6}  {each['from']:<20} {each['telling']:<12} {each['at'][:16]}  {first}")
    rows = store.still_open()
    if rows:
        print("From before hearth kept these:")
    for row in rows:
        agent = store.agent(row["agent"])
        first = row["text"].strip().splitlines()[0][:80] if row["text"].strip() else ""
        print(
            f"{row['id']:>6}  {agent.name if agent else row['agent']:<20} {row['kind']:<12} {row['at'][:16]}  {first}"
        )
    print(
        "Answer one by replying to it in your DMs with hearth's bot, or reacting to it; `--close N` closes it without "
        "words, and `--close-before N` one from before."
        if told or rows
        else "Nothing is open."
    )


def agents() -> None:
    config = configuration.load()
    store = Store(config.db)
    for agent in store.agents():
        here = store.where(agent.here) if agent.here else "nowhere"
        why = f": {agent.why}" if agent.why else ""
        print(f"{agent.id:>4}  {agent.name:<24} {agent.state:<8} {agent.model:<20} {here}{why}")
