"""`wick`: set it up, check a room, run it, and see who's here.

- `wick init`: write `~/.config/wick/config.toml` and `secrets.env` to fill in.
- `wick check`: start one room and ask Claude Code in it to say hello, to see
  the login and the room work, without Discord. `wick check gpt-…` asks Codex.
- `wick serve`: connect the bot and carry on every agent, until stopped, with
  what they serve at `http://<name>.localhost` (`wick.web`). It starts hearth
  too, if nothing runs it yet: `hearth serve` runs it by itself.
- `wick agents`: every agent, their state, and where their words go.
- `wick lend`, `wick unlend`, `wick lent`: lend a folder of yours to
  agents' rooms, take it back, and see what's lent.
- `wick offer`, `wick unoffer`, `wick offered`: the same for an MCP server
  of yours, which runs on your machine for each agent who takes it.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys
from pathlib import Path

from wick import config as configuration
from wick import hearth, lending, offering, room
from wick.store import Store


def main() -> None:
    parser = argparse.ArgumentParser(prog="wick")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="write the config and secrets to fill in")
    checking = commands.add_parser("check", help="start one room, and have Claude Code in it say hello, or Codex")
    checking.add_argument("model", nargs="?", help="the model to ask: config.toml's unless you say")
    serving = commands.add_parser("serve", help="connect the bot and carry on every agent")
    serving.add_argument(
        "-v", "--verbose", action="store_true", help="say what each room's Claude Code writes to stderr"
    )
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
    offer = commands.add_parser(
        "offer",
        help="offer agents an MCP server that runs on your machine, outside their rooms",
        usage="wick offer NAME [AGENT ...] [--everyone] [--on] -- COMMAND ...",
    )
    offer.add_argument("name", help="its name in their ~/mcp.json")
    offer.add_argument("agents", nargs="*", help="the agents, by name")
    offer.add_argument("--everyone", action="store_true", help="every agent, those to come included")
    offer.add_argument("--on", action="store_true", help="on without their taking it: they can turn it off")
    unoffer = commands.add_parser("unoffer", help="take back an MCP server offered to agents")
    unoffer.add_argument("name")
    unoffer.add_argument("agents", nargs="*", help="the agents, by name")
    unoffer.add_argument("--everyone", action="store_true", help="what was offered to every agent")
    commands.add_parser("offered", help="what's offered, and to whom")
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
        case "check":
            asyncio.run(check(args.model))
        case "serve":
            serve(verbose=args.verbose)
        case "agents":
            agents()
        case "feedback":
            asyncio.run(feedback_on(args.close, args.close_before))
        case "offer" | "unoffer" | "offered":
            config = configuration.load()
            store = Store(config.db)
            try:
                if args.command == "offer":
                    said = offering.offer(
                        config, store, args.name, command, args.agents, everyone=args.everyone, on=args.on
                    )
                elif args.command == "unoffer":
                    said = offering.unoffer(store, config, args.name, args.agents, everyone=args.everyone)
                else:
                    said = offering.listed(store)
            except ValueError as refused:
                sys.exit(f"wick: {refused}")
            print(said)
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


def ready(harness: str = "claude") -> tuple[configuration.Config, dict[str, str]]:
    """What wick needs before any room starts, for agents on `harness`, and on Codex too if it's on."""
    config = configuration.load()
    secrets = configuration.secrets()
    if harness == "claude":
        room.write_login(config, secrets)
    room.ensure_tools()
    if config.codex:
        room.ensure_codex(config)
    room.ensure_image()
    return config, secrets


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

    async def run() -> None:
        from wick.web import Visitors, Web

        running = hearth.running(config.world, port=config.hearth_port, url=config.hearth_url, pages=config.pages_url)
        async with running as socket:
            login = await hearth.login_of_wick(config.world, configuration.CONFIG_DIR / "hearth-login")
            async with Bot(config, Store(config.db), hearth.Hearth(socket, login)) as bot:
                seen, visitors = Web(bot.hub), Visitors(bot.hub)
                await seen.start()
                if config.pages_url:
                    await visitors.start()
                try:
                    await bot.start(token)
                finally:
                    await bot.hub.stop()
                    await seen.stop()
                    await visitors.stop()

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())
    for name in room.running():
        print(f"stopping {name}")
    for agent in Store(config.db).agents(living=True):
        room.stop(agent.id)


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
