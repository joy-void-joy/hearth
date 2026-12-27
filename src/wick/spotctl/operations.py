"""What can be done with Spotify, shared by the CLI and the MCP server.

Each function's name, signature and docstring are also its MCP tool's, so the
docstrings are written for whoever is choosing a tool. Answers are reduced to what
a reader needs, since a raw API object is mostly fields no one asked for.

Written against the Web API as it stands for Development Mode apps created since
February 2026: `/playlists/{id}/items` rather than `/tracks`, and `/me/library`
rather than the per-type library endpoints.
"""

from collections.abc import Callable, Iterator, Sequence
from typing import Any, Literal
from urllib.parse import quote, urlsplit

from wick.spotctl.client import SpotifyError, call

SearchType = Literal["track", "album", "artist", "playlist", "show", "episode", "audiobook"]
TimeRange = Literal["short_term", "medium_term", "long_term"]

LIBRARY_BATCH = 40
PLAYLIST_BATCH = 100


def _clock(milliseconds: int | None) -> str | None:
    if milliseconds is None:
        return None
    minutes, seconds = divmod(milliseconds // 1000, 60)
    return f"{minutes}:{seconds:02d}"


def _names(people: list[dict[str, Any]] | None) -> list[str]:
    return [each["name"] for each in people or [] if each.get("name")]


def _summary(item: dict[str, Any] | None) -> dict[str, Any] | None:
    if not item:
        return None
    kind = item.get("type")
    summary = {"type": kind, "name": item.get("name"), "uri": item.get("uri")}
    match kind:
        case "track":
            summary["artists"] = _names(item.get("artists"))
            summary["album"] = (item.get("album") or {}).get("name")
            summary["duration"] = _clock(item.get("duration_ms"))
        case "episode":
            summary["show"] = (item.get("show") or {}).get("name")
            summary["duration"] = _clock(item.get("duration_ms"))
        case "album":
            summary["artists"] = _names(item.get("artists"))
            summary["release_date"] = item.get("release_date")
            summary["total_tracks"] = item.get("total_tracks")
        case "artist":
            summary["genres"] = item.get("genres") or []
        case "playlist":
            summary["owner"] = (item.get("owner") or {}).get("display_name")
            summary["public"] = item.get("public")
            # Development Mode apps get `items`; others may still get `tracks`.
            summary["total_items"] = (item.get("items") or item.get("tracks") or {}).get("total")
        case "show":
            summary["total_episodes"] = item.get("total_episodes")
        case "audiobook":
            summary["authors"] = _names(item.get("authors"))
    return summary


def _page(
    payload: dict[str, Any],
    entry: Callable[[dict[str, Any]], dict[str, Any] | None] = lambda each: each,
) -> dict[str, Any]:
    """Reduce a paging object, leaving out the null entries Spotify sometimes returns."""
    summaries = (_summary(entry(each)) for each in payload.get("items") or [] if each)
    return {
        "total": payload.get("total"),
        "offset": payload.get("offset"),
        "items": [each for each in summaries if each],
    }


def _wrapped_item(entry: dict[str, Any]) -> dict[str, Any] | None:
    return entry.get("item") or entry.get("track")


def _segments(link: str) -> list[str]:
    parts = urlsplit(link)
    if parts.hostname != "open.spotify.com":
        return []
    return [each for each in parts.path.split("/") if each]


def is_reference(value: str) -> bool:
    """Say whether a string is a Spotify URI or link, rather than words to search for."""
    return value.startswith("spotify:") or len(_segments(value)) >= 2


def _uri(value: str) -> str:
    """Turn a Spotify URI or open.spotify.com link into a URI."""
    if value.startswith("spotify:"):
        return value
    segments = _segments(value)
    if len(segments) >= 2:
        return f"spotify:{segments[-2]}:{segments[-1]}"
    raise SpotifyError(f"Not a Spotify URI or link: {value}")


def _playlist_id(value: str) -> str:
    """Take a playlist's ID, URI or link, and give its ID."""
    if value.startswith("spotify:") or "/" in value:
        return quote(_uri(value).rpartition(":")[2], safe="")
    return quote(value, safe="")


def _batches(items: Sequence[str], size: int) -> Iterator[Sequence[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def whoami() -> dict[str, Any]:
    """Show the Spotify account this is logged in as."""
    me = call("GET", "/me")
    return {"display_name": me.get("display_name"), "id": me.get("id")}


def now_playing() -> dict[str, Any]:
    """Show what's playing, on which device, and the shuffle, repeat and volume settings."""
    state = call("GET", "/me/player", {"additional_types": "track,episode"})
    if not state:
        return {"is_playing": False, "item": None, "device": None}
    device = state.get("device") or {}
    return {
        "is_playing": state.get("is_playing"),
        "item": _summary(state.get("item")),
        "progress": _clock(state.get("progress_ms")),
        "shuffle": state.get("shuffle_state"),
        "repeat": state.get("repeat_state"),
        "context": (state.get("context") or {}).get("uri"),
        "device": {
            "id": device.get("id"),
            "name": device.get("name"),
            "type": device.get("type"),
            "volume_percent": device.get("volume_percent"),
        },
    }


def devices() -> list[dict[str, Any]]:
    """List the devices Spotify can currently play on."""
    found = call("GET", "/me/player/devices") or {}
    return [
        {
            "id": each.get("id"),
            "name": each.get("name"),
            "type": each.get("type"),
            "is_active": each.get("is_active"),
            "volume_percent": each.get("volume_percent"),
        }
        for each in found.get("devices") or []
    ]


def play(uris: list[str] | None = None, device_id: str | None = None) -> str:
    """Start playback, or resume it if no URIs are given.

    Args:
        uris: Spotify URIs or links. Either any number of tracks and episodes, played
            in order, or exactly one album, artist, playlist or show.
        device_id: The device to play on, from `devices`. Defaults to the active one.
    """
    body: dict[str, Any] | None = None
    if uris:
        resolved = [_uri(each) for each in uris]
        playable_singly = [each.split(":")[1] in ("track", "episode") for each in resolved]
        if all(playable_singly):
            body = {"uris": resolved}
        elif len(resolved) == 1:
            body = {"context_uri": resolved[0]}
        else:
            raise SpotifyError("Pass either tracks and episodes, or exactly one album, artist, playlist or show.")
    call("PUT", "/me/player/play", {"device_id": device_id} if device_id else None, body)
    return "Playing."


def pause() -> str:
    """Pause playback."""
    call("PUT", "/me/player/pause")
    return "Paused."


def next_track() -> str:
    """Skip to the next item."""
    call("POST", "/me/player/next")
    return "Skipped to the next item."


def previous_track() -> str:
    """Go back to the previous item."""
    call("POST", "/me/player/previous")
    return "Went back to the previous item."


def seek(seconds: int) -> str:
    """Jump to a position in the current item, in seconds from its start."""
    call("PUT", "/me/player/seek", {"position_ms": seconds * 1000})
    return f"Moved to {_clock(seconds * 1000)}."


def set_volume(percent: int) -> str:
    """Set the active device's volume, from 0 to 100."""
    call("PUT", "/me/player/volume", {"volume_percent": percent})
    return f"Volume set to {percent}%."


def set_shuffle(enabled: bool) -> str:
    """Turn shuffle on or off."""
    call("PUT", "/me/player/shuffle", {"state": "true" if enabled else "false"})
    return f"Shuffle {'on' if enabled else 'off'}."


def set_repeat(mode: Literal["off", "track", "context"]) -> str:
    """Set repeat: `off`, the current `track`, or the current album or playlist (`context`)."""
    call("PUT", "/me/player/repeat", {"state": mode})
    return f"Repeat set to {mode}."


def transfer_playback(device_id: str, start_playing: bool = False) -> str:
    """Move playback to another device, from `devices`, optionally starting it there."""
    call("PUT", "/me/player", body={"device_ids": [device_id], "play": start_playing})
    return "Moved playback."


def queue() -> dict[str, Any]:
    """Show what's playing and what's queued after it."""
    state = call("GET", "/me/player/queue") or {}
    upcoming = (_summary(each) for each in state.get("queue") or [])
    return {
        "currently_playing": _summary(state.get("currently_playing")),
        "queue": [each for each in upcoming if each],
    }


def add_to_queue(uri: str) -> str:
    """Add one track or episode, by Spotify URI or link, to the end of the queue."""
    call("POST", "/me/player/queue", {"uri": _uri(uri)})
    return "Added to the queue."


def search(
    query: str,
    types: list[SearchType] | None = None,
    limit: int = 10,
    offset: int = 0,
) -> dict[str, Any]:
    """Search Spotify's catalog. Results are keyed by plural type (`tracks`, `albums`).

    Args:
        query: What to look for. Spotify's filters work, as in `artist:Nina Simone`.
        types: What kinds of thing to find. Defaults to tracks.
        limit: Results per type. Use at least 2: Spotify ranks a single result differently.
            Its docs give 10 as the most for this kind of app, so don't rely on more.
        offset: How many results to skip, to read further.
    """
    params = {"q": query, "type": ",".join(types or ["track"]), "limit": limit, "offset": offset}
    found = {}
    for kind, results in call("GET", "/search", params).items():
        # Left out: Spotify's `total` here changes with `limit`, from 7 to 923 for one query.
        page = _page(results)
        del page["total"]
        found[kind] = page
    return found


def saved_tracks(limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """List the tracks saved in the library, newest first. `limit` goes up to 50."""
    return _page(call("GET", "/me/tracks", {"limit": limit, "offset": offset}), _wrapped_item)


def in_library(uris: list[str]) -> dict[str, bool]:
    """Check whether items, by Spotify URI or link, are saved in the library."""
    resolved = [_uri(each) for each in uris]
    answers: dict[str, bool] = {}
    for batch in _batches(resolved, LIBRARY_BATCH):
        saved = call("GET", "/me/library/contains", {"uris": ",".join(batch)})
        answers.update(zip(batch, saved, strict=True))
    return answers


def save_to_library(uris: list[str]) -> str:
    """Save items to the library: tracks, albums, episodes, shows or audiobooks."""
    resolved = [_uri(each) for each in uris]
    for batch in _batches(resolved, LIBRARY_BATCH):
        call("PUT", "/me/library", {"uris": ",".join(batch)})
    return f"Saved {len(resolved)} item(s)."


def remove_from_library(uris: list[str]) -> str:
    """Remove items, by Spotify URI or link, from the library."""
    resolved = [_uri(each) for each in uris]
    for batch in _batches(resolved, LIBRARY_BATCH):
        call("DELETE", "/me/library", {"uris": ",".join(batch)})
    return f"Removed {len(resolved)} item(s)."


def playlists(limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """List the user's playlists. `limit` goes up to 50."""
    return _page(call("GET", "/me/playlists", {"limit": limit, "offset": offset}))


def playlist_items(playlist: str, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """List a playlist's tracks and episodes, by its ID, URI or link. `limit` goes up to 50.

    Spotify only returns these for playlists the user owns or collaborates on.
    """
    path = f"/playlists/{_playlist_id(playlist)}/items"
    return _page(call("GET", path, {"limit": limit, "offset": offset}), _wrapped_item)


def create_playlist(name: str, description: str | None = None, public: bool = False) -> dict[str, Any]:
    """Create a playlist for the user, private unless `public` is set."""
    body: dict[str, Any] = {"name": name, "public": public}
    if description:
        body["description"] = description
    return _summary(call("POST", "/me/playlists", body=body)) or {}


def add_to_playlist(playlist: str, uris: list[str], position: int | None = None) -> str:
    """Add tracks or episodes to a playlist, at a zero-based position or else at the end."""
    resolved = [_uri(each) for each in uris]
    path = f"/playlists/{_playlist_id(playlist)}/items"
    for index, batch in enumerate(_batches(resolved, PLAYLIST_BATCH)):
        body: dict[str, Any] = {"uris": list(batch)}
        if position is not None:
            body["position"] = position + index * PLAYLIST_BATCH
        call("POST", path, body=body)
    return f"Added {len(resolved)} item(s)."


def remove_from_playlist(playlist: str, uris: list[str]) -> str:
    """Remove every occurrence of these tracks or episodes from a playlist."""
    resolved = [_uri(each) for each in uris]
    path = f"/playlists/{_playlist_id(playlist)}/items"
    for batch in _batches(resolved, PLAYLIST_BATCH):
        call("DELETE", path, body={"items": [{"uri": each} for each in batch]})
    return f"Removed {len(resolved)} item(s)."


def recently_played(limit: int = 20) -> list[dict[str, Any]]:
    """List recently played tracks, newest first, each with `played_at`. `limit` goes up to 50."""
    history = call("GET", "/me/player/recently-played", {"limit": limit}) or {}
    return [
        {**(_summary(_wrapped_item(each)) or {}), "played_at": each.get("played_at")}
        for each in history.get("items") or []
    ]


def top_items(
    kind: Literal["tracks", "artists"] = "tracks",
    time_range: TimeRange = "medium_term",
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """List the user's most played tracks or artists.

    Args:
        kind: `tracks` or `artists`.
        time_range: About 4 weeks (`short_term`), 6 months (`medium_term`) or a year (`long_term`).
        limit: How many, up to 50.
        offset: How many to skip, to read further.
    """
    params = {"time_range": time_range, "limit": limit, "offset": offset}
    return _page(call("GET", f"/me/top/{kind}", params))
