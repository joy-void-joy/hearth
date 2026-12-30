"""A tool of hearth's that changes reaches sessions begun before it did: under a new name, since Claude Code keeps it as it was under the old one."""

from __future__ import annotations

from typing import Any

import pytest
from test_hub import BEN, hub, runner, spawn  # noqa: F401 - `hub` is a fixture

from wick import room, tools
from wick.guide import guide
from wick.hub import Hub
from wick.store import Someone


def served(hub: Hub, agent_id: int, monkeypatch: pytest.MonkeyPatch) -> dict[str, set[str]]:  # noqa: F811
    """Which tools each of hearth's servers has, as an agent's Claude Code starts."""
    found: dict[str, set[str]] = {}
    original = tools.create_sdk_mcp_server

    def capture(name: str, version: str = "1.0.0", tools: list[Any] | None = None) -> Any:
        found[name] = {t.name for t in tools or []}
        return original(name, version=version, tools=tools)

    with monkeypatch.context() as patched:
        patched.setattr(tools, "create_sdk_mcp_server", capture)
        options = runner(hub, agent_id).options({"time": {"command": "uvx"}})
    assert isinstance(options.mcp_servers, dict) and set(options.mcp_servers) == {"time", *found}
    return found


def notices(hub: Hub, agent_id: int) -> list[str]:  # noqa: F811
    return [i.text for i in hub.store.unread(agent_id) if i.kind == "notice" and "hearth's tools" in i.text]


async def test_a_changed_tool_moves_to_a_new_server_and_the_rest_stay(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada = await spawn(hub, name="ada")
    everything = served(hub, ada, monkeypatch)["hearth"]
    assert {"react", "look", "read"} <= everything
    hub.store.update_agent(ada, session="s")
    assert served(hub, ada, monkeypatch) == {"hearth": everything} and notices(hub, ada) == []

    monkeypatch.setitem(tools.MESSAGE, "description", "Said otherwise.")
    by_message = {"react", "edit", "withdraw", "ask_to_quote", "let_quote"}
    moved = {"hearth": everything - by_message, "hearth-2": by_message}
    assert served(hub, ada, monkeypatch) == moved
    (told,) = notices(hub, ada)
    assert "`mcp__hearth-2__react`" in told and "`look`" not in told
    assert not any(i.wakes for i in hub.store.unread(ada) if i.text == told)
    assert served(hub, ada, monkeypatch) == moved and len(notices(hub, ada)) == 1

    monkeypatch.setitem(tools.MESSAGE, "description", "And again.")
    assert served(hub, ada, monkeypatch)["hearth-3"] == by_message
    kit = await spawn(hub, name="kit")
    assert served(hub, kit, monkeypatch) == {"hearth": everything} and notices(hub, kit) == []


async def test_a_session_from_before_hearth_kept_this_gets_every_tool_anew(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada = await spawn(hub, name="ada")
    hub.store.update_agent(ada, session="s")
    found = served(hub, ada, monkeypatch)
    assert set(found) == {"hearth-2"} and "react" in found["hearth-2"]
    (told,) = notices(hub, ada)
    assert "may have changed" in told and "`mcp__hearth-2__look`" in told
    assert served(hub, ada, monkeypatch) == found and len(notices(hub, ada)) == 1


async def test_a_session_that_had_a_tool_now_gone_is_told_once_what_does_what_it_did(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada = await spawn(hub, name="ada")
    everything = served(hub, ada, monkeypatch)["hearth"]
    hub.store.update_agent(ada, session="s")
    hub.store.give_tool(ada, "start_thread", "as it was", 1)
    assert served(hub, ada, monkeypatch) == {"hearth": everything} and "start_thread" not in everything
    (told,) = notices(hub, ada)
    assert (
        told == "`start_thread` is no longer among hearth's tools: `start_circle` opens a thread, `within` a channel."
    )
    assert not any(i.wakes for i in hub.store.unread(ada) if i.text == told)
    served(hub, ada, monkeypatch)
    assert len(notices(hub, ada)) == 1
    # Gone and changed together: one notice, what's gone first, so "the rest" is the rest.
    hub.store.give_tool(ada, "start_thread", "as it was", 1)
    monkeypatch.setitem(tools.MESSAGE, "description", "Said otherwise.")
    served(hub, ada, monkeypatch)
    both = notices(hub, ada)[-1]
    assert both.startswith("`start_thread` is no longer") and both.endswith("The rest are as they were.")
    kit = await spawn(hub, name="kit")
    served(hub, kit, monkeypatch)
    assert notices(hub, kit) == []


async def test_a_fork_has_the_tools_as_the_session_it_starts_from_does(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada = await spawn(hub, name="ada")
    served(hub, ada, monkeypatch)
    hub.store.update_agent(ada, session="s")
    monkeypatch.setitem(tools.MESSAGE, "description", "Said otherwise.")
    before = served(hub, ada, monkeypatch)
    monkeypatch.setattr("wick.room.fork_session", lambda *a, **k: True)
    fork = await hub.spawn(
        by=Someone("person", BEN.id, BEN.display),
        place=21,
        topic=None,
        message=None,
        model="m",
        name="kit",
        fork_of=ada,
    )
    assert served(hub, fork.id, monkeypatch) == before and notices(hub, fork.id) == []


async def test_no_other_server_takes_the_name_of_one_of_hearths(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    home = room.home_of(hub.config, ada)
    home.mkdir(parents=True)
    (home / "mcp.json").write_text('{"mcpServers": {"hearth-2": {"command": "x"}, "hearths": {"command": "y"}}}')
    own, problem = room.own_mcp(hub.config, ada)
    assert own == {"hearths": {"command": "y"}}
    assert problem is not None and "`hearth-2` is the name of hearth's own tools" in problem


async def test_agents_are_told_what_hearths_app_is_called(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")

    def react() -> str:
        return next(t.description for t in tools.made_for(hub, runner(hub, ada)) if t.name == "react")

    assert react().endswith("It shows as coming from hearth's app on Discord.")
    hub.app = "Wick"
    assert react().endswith("It shows as coming from Wick, hearth's app on Discord.")
    assert "Wick is hearth's app on Discord" in guide(warn_at=1, last_warning_at=1, app="Wick")
    assert "app on Discord" not in guide(warn_at=1, last_warning_at=1)
