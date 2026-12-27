"""What an agent knows of hearth's tools: each loaded whole as their session starts, and each named where they'd learn of it."""

from __future__ import annotations

from test_hub import hub, runner, spawn  # noqa: F401 - `hub` is a fixture

from wick import tools
from wick.guide import guide
from wick.hub import Hub

LEFT_TO_THEIR_OWN = {
    "react": "it answers something just read, so it's looked for then",
    "start_thread": "it's a way to open a conversation, which `send` and `start_circle` already offer",
    "bring_in": "it adds someone to a circle or thread already open, so it's looked for then",
    "carry_on": "it's open only to someone started to carry on as another, and what they read on arriving names it",
    "let_quote": "it answers an ask, and the ask names it",
}
"""Tools the guide doesn't name, each with why. Any other is named there: a tool someone wouldn't think to look for
is one they don't know they can use."""


async def test_hearths_tools_are_loaded_whole_as_a_session_starts(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    options = runner(hub, ada).options({"time": {"command": "uvx"}})
    assert isinstance(options.mcp_servers, dict)
    hearths = {name: server for name, server in options.mcp_servers.items() if tools.room.HEARTHS.fullmatch(name)}
    assert hearths and all(server.get("alwaysLoad") is True for server in hearths.values())
    assert "alwaysLoad" not in options.mcp_servers["time"], "an agent's own servers are theirs to configure"


async def test_every_tool_is_named_in_the_guide_or_left_to_its_own_on_purpose(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    names = {each.name for each in tools.made_for(hub, runner(hub, ada))}
    told = guide(host=None, warn_at=1, last_warning_at=1)
    unnamed = {name for name in names if f"`{name}`" not in told}
    assert unnamed - LEFT_TO_THEIR_OWN.keys() == set(), "name it in the guide, or say here why it isn't"
    assert LEFT_TO_THEIR_OWN.keys() - unnamed == set(), "named in the guide now, or gone: take it off the list"
