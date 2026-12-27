"""The MCP server: each operation served as a tool under its own name and docstring."""

from collections.abc import Callable
from functools import wraps
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from wick.spotctl import operations as ops
from wick.spotctl.client import WHOSE, SpotifyError, load_session

READS: list[Callable[..., Any]] = [
    ops.whoami,
    ops.now_playing,
    ops.devices,
    ops.queue,
    ops.search,
    ops.saved_tracks,
    ops.in_library,
    ops.playlists,
    ops.playlist_items,
    ops.recently_played,
    ops.top_items,
]
CHANGES: list[Callable[..., Any]] = [
    ops.play,
    ops.pause,
    ops.next_track,
    ops.previous_track,
    ops.seek,
    ops.set_volume,
    ops.set_shuffle,
    ops.set_repeat,
    ops.transfer_playback,
    ops.add_to_queue,
    ops.save_to_library,
    ops.create_playlist,
    ops.add_to_playlist,
]
REMOVES: list[Callable[..., Any]] = [ops.remove_from_library, ops.remove_from_playlist]

LENT = (
    "{whose}'s own Spotify account, which they lent to whoever takes this. What's done here is done as them: what plays "
    "is on their devices, and what changes is their library. What it shows of them is theirs, so it's for them to say "
    "who else hears of it. Playing needs a device of theirs with Spotify open: `devices` lists them. If a tool says it isn't "
    "connected any more, they took it back."
)


def _reporting_failures(function: Callable[..., Any]) -> Callable[..., Any]:
    """Let a Spotify failure reach the client in its own words: the SDK withholds any other exception's text."""

    @wraps(function)
    def tool(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except SpotifyError as error:
            raise ToolError(str(error)) from error

    return tool


def build_server() -> MCPServer:
    server = MCPServer(
        "spotify",
        instructions=(LENT.format(whose=WHOSE)),
    )
    groups = [
        (READS, ToolAnnotations(read_only_hint=True)),
        (CHANGES, ToolAnnotations(read_only_hint=False, destructive_hint=False)),
        (REMOVES, ToolAnnotations(read_only_hint=False, destructive_hint=True)),
    ]
    session = load_session()
    if session is not None and not session.can_change:
        groups = groups[:1]  # Spotify would refuse the rest
    for functions, annotations in groups:
        for function in functions:
            server.add_tool(_reporting_failures(function), annotations=annotations, structured_output=False)
    return server


def main() -> None:
    build_server().run()
