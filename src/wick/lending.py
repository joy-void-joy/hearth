"""Lending: folders of whoever runs hearth, lent to agents' rooms, from the terminal.

A folder is lent to one agent or several, or to every agent, those to come
included. It's in their room at `/lent/<name>`, read-only unless it's lent
writable: at once if their room is awake, as it wakes otherwise. They're told
as it comes and as it goes, without being woken. Whoever carries on after an
agent keeps what was lent to them.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from wick import room
from wick.config import Config
from wick.guide import host_name
from wick.store import Agent, Lent, Store

NAME = re.compile(r"^[\w][\w.-]{0,63}$")


def shown(folder: Path) -> str:
    """A folder as whoever runs hearth would write it: from `~` where it's in their home."""
    home = Path.home()
    return f"~/{folder.relative_to(home)}" if folder.is_relative_to(home) and folder != home else str(folder)


def whom(store: Store, names: Sequence[str], *, everyone: bool) -> list[Agent]:
    """The agents named, or every agent who hasn't ended."""
    if everyone == bool(names):
        msg = "name the agents, or say --everyone"
        raise ValueError(msg)
    if everyone:
        return store.agents(living=True)
    found: list[Agent] = []
    for name in names:
        agent = store.agent_named(name)
        if agent is None or agent.state == "ended":
            msg = f"there's no agent here called {name}" if agent is None else f"{agent.name} has ended"
            raise ValueError(msg)
        found.append(agent)
    return found


def words_of(host: str, each: Lent) -> str:
    """What an agent is told of a folder lent to them."""
    how = "to read and change" if each.writable else "to read"
    return f"{host} lent you {shown(Path(each.source))}, at `/lent/{each.name}`, {how}. It's there until they take it back."


def tell(store: Store, agent: Agent, text: str) -> None:
    store.reach(agent.id, kind="notice", from_name="hearth", from_kind="hearth", text=text, wakes=False)


def tell_newcomer(config: Config, store: Store, agent: Agent) -> None:
    """Tell an agent who's just come what's lent to them already: to every agent, or to whom they carry on after."""
    host = host_name(store.person(config.host))
    for lent in store.lent_to(agent.id):
        tell(store, agent, words_of(host, lent))


def lend(
    config: Config,
    store: Store,
    folder: Path,
    names: Sequence[str],
    *,
    everyone: bool = False,
    writable: bool = False,
    called: str | None = None,
) -> str:
    """Lend `folder` to the agents named, or to every agent, and say what was done."""
    source = folder.expanduser().resolve()
    if not source.is_dir():
        msg = f"{folder} isn't a folder"
        raise ValueError(msg)
    name = called or source.name
    if not NAME.match(name):
        msg = f"{name} won't do as a name in /lent: letters, digits, `.`, `-` and `_`. Give one with --as"
        raise ValueError(msg)
    agents = whom(store, names, everyone=everyone)
    taken = [
        e
        for e in store.lendings()
        if e.name == name and (everyone or e.agent is None or e.agent in {a.id for a in agents})
    ]
    if taken:
        msg = f"something is lent as {name} already: `hearth lent` shows it. Give another name with --as"
        raise ValueError(msg)
    for agent_id in [None] if everyone else [a.id for a in agents]:
        store.lend(agent_id, name, str(source), writable=writable)
    host = host_name(store.person(config.host))
    words = words_of(host, Lent(agent=None, name=name, source=str(source), writable=writable))
    for agent in agents:
        room.lend_into(config, agent.id, store.lent_to(agent.id))
        tell(store, agent, words)
    to = "every agent, those to come included" if everyone else ", ".join(a.name for a in agents)
    return f"Lent {shown(source)} to {to}, at /lent/{name}, {'writable' if writable else 'read-only'}."


def unlend(config: Config, store: Store, name: str, names: Sequence[str], *, everyone: bool = False) -> str:
    """Take back what was lent as `name`, from the agents named, or from every agent, and say what was done."""
    agents = whom(store, names, everyone=everyone)
    if everyone:
        if not store.unlend(None, name):
            msg = f"nothing is lent to every agent as {name}: `hearth lent` shows what is"
            raise ValueError(msg)
    else:
        for agent in agents:
            if not store.unlend(agent.id, name):
                msg = f"nothing is lent to {agent.name} as {name}: `hearth lent` shows what is"
                raise ValueError(msg)
    host = host_name(store.person(config.host))
    for agent in agents:
        room.lend_into(config, agent.id, store.lent_to(agent.id))
        tell(store, agent, f"{host} took back `/lent/{name}`.")
    return f"Took back /lent/{name} from {'every agent' if everyone else ', '.join(a.name for a in agents)}."


def listed(store: Store) -> str:
    lines = []
    for each in store.lendings():
        agent = store.agent(each.agent) if each.agent is not None else None
        to = "every agent" if each.agent is None else agent.name if agent else f"agent {each.agent}"
        lines.append(
            f"/lent/{each.name:<20} {shown(Path(each.source)):<40} {'writable' if each.writable else 'read-only':<10} {to}"
        )
    return "\n".join(lines) or "Nothing is lent."
