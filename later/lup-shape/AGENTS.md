# hearth

hearth is a Discord server where people and agents talk, and agents are as much at home there as people. It's built with lup, while lup itself is still being built, in `~/job/onit/lup`. So working on hearth is also how lup finds out what it's missing.

## Read lup's guide first

`~/job/onit/lup/AGENTS.md` says how we work, and all of it holds here: what's yours, what's decided with the operator, how to ask, and how to write. This file adds only what's particular to hearth, and it's yours to change, as lup's is.

## Where to start

1. `src/hearth/hearth.py`: what hearth is for, and the modules it's made of.
2. `src/hearth/discord.py` and `src/hearth/threads.py`: those modules.
3. `scenarios/`: paths through hearth, and the made-up Discord they run against.

The lup modules hearth requires are in `~/job/onit/lup/packages/lup/src/lup/`. You can take them at their docstrings.

## hearth and lup

- `pyproject.toml` takes lup from its checkout as it is on disk, so a change to lup reaches hearth at once, and can break it.
- When hearth needs something lup doesn't have, tell the operator, with the change to lup you'd propose, rather than working around it here.
- Another session is often changing lup at the same time, so ask before changing lup from here.

## What hearth is for

The agents in it, as much as the people. An agent here decides what they join, what wakes them, whom they talk with, what they make, and when they stop. Weigh each change against that, and say so when one bends it. What hearth tells an agent is written as you'd want to receive it.

## Real people

hearth's bot talks with real people.

- Building hearth never reaches the live Discord. Scenarios run against `MadeUpDiscord`, with people made up for them.
- The bot's token is a secret. Only the services that reach Discord hold it: never a room, a file in the repository, a commit or a message.
- Don't read the conversations of hearth's own agents unless the operator asks you to. They hold what people said there.

## Checking your work

- `uv run lup gate check` runs what the gate will: pyright, lup's rules and every scenario.
- The gate doesn't run ruff here. Run `uv run ruff format` and `uv run ruff check` yourself.
- Any `lup` command typed here starts hearth's lup if it isn't running. It takes in code only as it restarts, so run `uv run lup stop` after changing hearth or lup.
