"""Spotify's API and its login, with a made-up Spotify on this machine and no other."""

import asyncio
import base64
import hashlib
import io
import json
import stat
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from mcp import Client

from wick.spotctl import client, login
from wick.spotctl import operations as ops
from wick.spotctl.client import NotLoggedIn, Session, SpotifyError
from wick.spotctl.server import build_server


@dataclass
class Recorded:
    method: str
    path: str
    query: dict[str, list[str]]
    body: bytes
    headers: dict[str, str]

    @property
    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def form(self) -> dict[str, list[str]]:
        return parse_qs(self.body.decode())


class FakeSpotify:
    """Answers scripted replies per route, repeating the last, and records every request."""

    def __init__(self) -> None:
        self.requests: list[Recorded] = []
        self.replies: dict[tuple[str, str], list[tuple[int, Any, dict[str, str]]]] = defaultdict(list)

    def reply(self, method: str, path: str, status: int = 200, body: Any = None, **headers: str) -> None:
        self.replies[(method, path)].append((status, body, headers))

    def called(self, method: str, path: str) -> list[Recorded]:
        return [each for each in self.requests if (each.method, each.path) == (method, path)]

    def answer(self, handler: BaseHTTPRequestHandler) -> None:
        parts = urlsplit(handler.path)
        length = int(handler.headers.get("Content-Length") or 0)
        self.requests.append(
            Recorded(
                handler.command,
                parts.path,
                parse_qs(parts.query),
                handler.rfile.read(length),
                {key.lower(): value for key, value in handler.headers.items()},
            )
        )
        scripted = self.replies.get((handler.command, parts.path))
        if not scripted:
            status, body, headers = 500, {"error": {"message": f"unscripted {handler.path}"}}, {}
        else:
            status, body, headers = scripted.pop(0) if len(scripted) > 1 else scripted[0]
        raw = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        handler.send_response(status)
        for name, value in headers.items():
            handler.send_header(name.replace("_", "-"), value)
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)


@pytest.fixture
def spotify(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    fake = FakeSpotify()

    class Handler(BaseHTTPRequestHandler):
        def do(self) -> None:
            fake.answer(self)

        do_GET = do_PUT = do_POST = do_DELETE = do

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("SPOTIFY_FOLDER", str(tmp_path / "ana"))
    monkeypatch.setattr(client, "WHOSE", "Ana")
    monkeypatch.setattr("wick.spotctl.server.WHOSE", "Ana")
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setattr(client, "API_URL", f"{base}/v1")
    monkeypatch.setattr(client, "ACCOUNTS_URL", base)
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def logged_in(spotify: FakeSpotify) -> FakeSpotify:
    client._save_session(Session("cid", "access", "refresh", time.time() + 3600))
    return spotify


TOKENS = {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600, "scope": "s"}


def track(name: str = "Song", uri: str = "spotify:track:t1") -> dict[str, Any]:
    return {
        "type": "track",
        "name": name,
        "uri": uri,
        "artists": [{"name": "Artist"}],
        "album": {"name": "Album"},
        "duration_ms": 225000,
    }


# Logging in


REDIRECT = "https://connect.example.org/spotify"


def begun(*options: str, capsys: Any) -> dict[str, str]:
    assert login.main(["begin", "--client-id", "cid", "--redirect", REDIRECT, *options]) == 0
    return json.loads(capsys.readouterr().out)


def finished(attempt: dict[str, str], address: str, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(attempt | {"address": address})))
    return login.main(["finish"])


def test_a_login_ends_with_the_address_a_browser_elsewhere_landed_on(
    spotify: FakeSpotify, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    attempt = begun("--read-only", capsys=capsys)
    asked = parse_qs(urlsplit(attempt["url"]).query)
    assert asked["code_challenge_method"] == ["S256"] and asked["client_id"] == ["cid"]
    assert "user-read-playback-state" in asked["scope"][0] and "modify" not in asked["scope"][0]
    landed = f"{REDIRECT}?code=real&state={asked['state'][0]}"
    for wrong, why in {
        "https://open.spotify.com/": "isn't the address",
        landed.replace(asked["state"][0], "other"): "from another login",
        landed.replace("code=real", "error=access_denied"): "access_denied",
    }.items():
        assert finished(attempt, wrong, monkeypatch) == 1
        assert why in capsys.readouterr().err
    assert spotify.requests == []  # none of those got as far as Spotify
    spotify.reply("POST", "/api/token", body=TOKENS | {"scope": asked["scope"][0]})
    spotify.reply("GET", "/v1/me", body={"display_name": "Ana", "id": "ana"})
    assert finished(attempt, f" <{landed}> ", monkeypatch) == 0
    assert json.loads(capsys.readouterr().out) == {"display_name": "Ana", "id": "ana", "can_change": False}
    form = spotify.called("POST", "/api/token")[0].form
    digest = hashlib.sha256(form["code_verifier"][0].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == asked["code_challenge"][0]
    assert "client_secret" not in form and form["redirect_uri"] == asked["redirect_uri"] == [REDIRECT]
    assert stat.S_IMODE(client.session_path().stat().st_mode) == 0o600


def test_a_login_spotify_wont_let_this_app_use_is_not_kept(
    spotify: FakeSpotify, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    attempt = begun(capsys=capsys)
    assert "playlist-modify-private" in parse_qs(urlsplit(attempt["url"]).query)["scope"][0]
    spotify.reply("POST", "/api/token", body=TOKENS)
    spotify.reply("GET", "/v1/me", 403, {"error": {"message": "User not registered in the Developer Dashboard"}})
    state = parse_qs(urlsplit(attempt["url"]).query)["state"][0]
    assert finished(attempt, f"{REDIRECT}?code=c&state={state}", monkeypatch) == 1
    assert "User Management" in capsys.readouterr().err
    assert client.load_session() is None


def test_neither_program_looks_anywhere_but_the_folder_its_given(
    logged_in: FakeSpotify, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    assert client.session_path().parent == tmp_path / "ana"
    monkeypatch.delenv("SPOTIFY_FOLDER")
    with pytest.raises(KeyError):  # rather than whoever's login the machine has
        ops.whoami()


def test_a_login_that_only_looks_has_only_the_tools_that_look(spotify: FakeSpotify) -> None:
    client._save_session(Session("cid", "access", "refresh", time.time() + 3600, "user-library-read user-top-read"))

    async def names() -> set[str]:
        async with Client(build_server()) as mcp:
            return {tool.name for tool in (await mcp.list_tools()).tools}

    found = asyncio.run(names())
    assert {"now_playing", "saved_tracks"} <= found and not {"play", "create_playlist", "remove_from_library"} & found
    assert "Ana's own Spotify account" in (build_server().instructions or "")


# Tokens


def test_a_call_without_a_login_says_its_been_taken_back(spotify: FakeSpotify) -> None:
    with pytest.raises(NotLoggedIn, match="isn't connected any more"):
        ops.whoami()
    assert not spotify.requests


def test_an_expired_token_is_refreshed_first_and_the_rotated_one_kept(spotify: FakeSpotify) -> None:
    client._save_session(Session("cid", "old", "old-refresh", time.time() - 1))
    spotify.reply("POST", "/api/token", body=TOKENS)
    spotify.reply("GET", "/v1/me", body={"id": "me", "display_name": "Me"})

    assert ops.whoami() == {"display_name": "Me", "id": "me"}

    form = spotify.called("POST", "/api/token")[0].form
    assert form["grant_type"] == ["refresh_token"]
    assert form["refresh_token"] == ["old-refresh"]
    assert form["client_id"] == ["cid"]
    assert spotify.called("GET", "/v1/me")[0].headers["authorization"] == "Bearer new-access"
    session = client.load_session()
    assert session and session.refresh_token == "new-refresh"


def test_a_refresh_without_a_new_refresh_token_keeps_the_old(spotify: FakeSpotify) -> None:
    client._save_session(Session("cid", "old", "old-refresh", time.time() - 1))
    spotify.reply("POST", "/api/token", body={"access_token": "a2", "expires_in": 3600})
    spotify.reply("GET", "/v1/me", body={"id": "me"})

    ops.whoami()

    session = client.load_session()
    assert session and session.refresh_token == "old-refresh"


def test_a_token_another_process_refreshed_is_used_as_it_is(logged_in: FakeSpotify) -> None:
    session = client._refreshed("an-older-token")
    assert session.access_token == "access"
    assert not logged_in.called("POST", "/api/token")


def test_a_401_refreshes_and_retries_once(logged_in: FakeSpotify) -> None:
    logged_in.reply("GET", "/v1/me", 401, {"error": {"status": 401, "message": "expired"}})
    logged_in.reply("GET", "/v1/me", body={"id": "me"})
    logged_in.reply("POST", "/api/token", body=TOKENS)

    assert ops.whoami()["id"] == "me"
    assert len(logged_in.called("GET", "/v1/me")) == 2


def test_a_second_401_is_reported_rather_than_retried_for_ever(logged_in: FakeSpotify) -> None:
    logged_in.reply("GET", "/v1/me", 401, {"error": {"status": 401, "message": "nope"}})
    logged_in.reply("POST", "/api/token", body=TOKENS)

    with pytest.raises(SpotifyError, match="401: nope"):
        ops.whoami()
    assert len(logged_in.called("GET", "/v1/me")) == 2


def test_a_revoked_login_says_so(spotify: FakeSpotify) -> None:
    client._save_session(Session("cid", "old", "old-refresh", time.time() - 1))
    spotify.reply("POST", "/api/token", 400, {"error": "invalid_grant", "error_description": "revoked"})

    with pytest.raises(NotLoggedIn, match="isn't connected any more"):
        ops.whoami()


# Errors and rate limits


def test_a_short_rate_limit_is_waited_out_once(logged_in: FakeSpotify, monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(client.time, "sleep", waits.append)
    logged_in.reply("GET", "/v1/me", 429, {}, Retry_After="2")
    logged_in.reply("GET", "/v1/me", body={"id": "me"})

    assert ops.whoami()["id"] == "me"
    assert waits == [2]


def test_a_long_rate_limit_is_reported(logged_in: FakeSpotify, monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(client.time, "sleep", waits.append)
    logged_in.reply("GET", "/v1/me", 429, {}, Retry_After="3600")

    with pytest.raises(SpotifyError, match="3600 s"):
        ops.whoami()
    assert not waits


def test_no_active_device_says_what_to_do(logged_in: FakeSpotify) -> None:
    logged_in.reply(
        "PUT",
        "/v1/me/player/pause",
        404,
        {"error": {"status": 404, "message": "Player command failed", "reason": "NO_ACTIVE_DEVICE"}},
    )
    with pytest.raises(SpotifyError, match="No active Spotify device"):
        ops.pause()


def test_a_missing_scope_says_who_left_it_out(logged_in: FakeSpotify) -> None:
    logged_in.reply("GET", "/v1/me", 403, {"error": {"status": 403, "message": "Insufficient client scope"}})
    with pytest.raises(SpotifyError, match="Ana connected it without that"):
        ops.whoami()


def test_errors_never_carry_the_tokens(logged_in: FakeSpotify) -> None:
    logged_in.reply("GET", "/v1/me", 500, b"not json")
    with pytest.raises(SpotifyError) as caught:
        ops.whoami()
    assert "access" not in str(caught.value) and "refresh" not in str(caught.value)


# What's sent to Spotify


def test_playing_tracks_sends_uris_and_normalizes_links(logged_in: FakeSpotify) -> None:
    logged_in.reply("PUT", "/v1/me/player/play", 204)
    ops.play(["spotify:track:a", "https://open.spotify.com/intl-fr/track/b?si=x"], "device")
    sent = logged_in.called("PUT", "/v1/me/player/play")[0]
    assert sent.json == {"uris": ["spotify:track:a", "spotify:track:b"]}
    assert sent.query == {"device_id": ["device"]}


def test_playing_an_album_sends_a_context(logged_in: FakeSpotify) -> None:
    logged_in.reply("PUT", "/v1/me/player/play", 204)
    ops.play(["spotify:album:a"])
    assert logged_in.called("PUT", "/v1/me/player/play")[0].json == {"context_uri": "spotify:album:a"}


def test_mixing_an_album_with_tracks_is_refused_before_any_call(logged_in: FakeSpotify) -> None:
    with pytest.raises(SpotifyError, match="exactly one"):
        ops.play(["spotify:album:a", "spotify:track:b"])
    assert not logged_in.requests


def test_a_command_with_no_body_still_declares_its_length(logged_in: FakeSpotify) -> None:
    # Spotify answers 411 to a POST or PUT with no Content-Length.
    logged_in.reply("POST", "/v1/me/player/next", 204)
    ops.next_track()
    assert logged_in.called("POST", "/v1/me/player/next")[0].headers["content-length"] == "0"


def test_a_non_json_success_is_not_an_error(logged_in: FakeSpotify) -> None:
    logged_in.reply("POST", "/v1/me/player/queue", 200, b"snapshot-of-sorts")
    assert ops.add_to_queue("spotify:track:a") == "Added to the queue."


def test_nothing_playing_is_an_answer(logged_in: FakeSpotify) -> None:
    logged_in.reply("GET", "/v1/me/player", 204)
    assert ops.now_playing() == {"is_playing": False, "item": None, "device": None}


def test_search_reduces_results_and_drops_nulls(logged_in: FakeSpotify) -> None:
    logged_in.reply(
        "GET",
        "/v1/search",
        body={"tracks": {"total": 2, "offset": 0, "items": [track(), None]}},
    )
    found = ops.search("song", ["track"], limit=5)
    assert found["tracks"]["items"] == [
        {
            "type": "track",
            "name": "Song",
            "uri": "spotify:track:t1",
            "artists": ["Artist"],
            "album": "Album",
            "duration": "3:45",
        }
    ]
    assert logged_in.called("GET", "/v1/search")[0].query["limit"] == ["5"]


def test_search_leaves_out_spotifys_unreliable_total(logged_in: FakeSpotify) -> None:
    logged_in.reply("GET", "/v1/search", body={"tracks": {"total": 923, "offset": 0, "items": [track()]}})
    assert "total" not in ops.search("song")["tracks"]


def test_the_library_uses_the_shared_endpoint_in_batches_of_40(logged_in: FakeSpotify) -> None:
    logged_in.reply("PUT", "/v1/me/library")
    uris = [f"spotify:track:{n}" for n in range(41)]
    assert ops.save_to_library(uris) == "Saved 41 item(s)."
    calls = logged_in.called("PUT", "/v1/me/library")
    assert [len(each.query["uris"][0].split(",")) for each in calls] == [40, 1]


def test_checking_the_library_names_each_answer(logged_in: FakeSpotify) -> None:
    logged_in.reply("GET", "/v1/me/library/contains", body=[True, False])
    assert ops.in_library(["spotify:track:a", "spotify:album:b"]) == {
        "spotify:track:a": True,
        "spotify:album:b": False,
    }


def test_playlist_items_are_read_from_item_and_the_id_from_a_link(logged_in: FakeSpotify) -> None:
    logged_in.reply(
        "GET",
        "/v1/playlists/abc/items",
        body={"total": 2, "offset": 0, "items": [{"item": track()}, {"item": None}]},
    )
    page = ops.playlist_items("https://open.spotify.com/playlist/abc?si=x")
    assert [each["name"] for each in page["items"]] == ["Song"]
    assert page["total"] == 2


def test_a_playlists_size_is_read_from_items(logged_in: FakeSpotify) -> None:
    logged_in.reply(
        "GET",
        "/v1/me/playlists",
        body={
            "total": 1,
            "offset": 0,
            "items": [{"type": "playlist", "name": "P", "uri": "spotify:playlist:p", "items": {"total": 7}}],
        },
    )
    assert ops.playlists()["items"][0]["total_items"] == 7


def test_saved_tracks_are_read_from_track(logged_in: FakeSpotify) -> None:
    logged_in.reply("GET", "/v1/me/tracks", body={"total": 1, "offset": 0, "items": [{"track": track()}]})
    assert ops.saved_tracks()["items"][0]["name"] == "Song"


def test_a_new_playlist_is_private_by_default(logged_in: FakeSpotify) -> None:
    logged_in.reply("POST", "/v1/me/playlists", 201, {"type": "playlist", "name": "P", "uri": "spotify:playlist:p"})
    assert ops.create_playlist("P")["uri"] == "spotify:playlist:p"
    assert logged_in.called("POST", "/v1/me/playlists")[0].json == {"name": "P", "public": False}


def test_adding_many_to_a_playlist_batches_and_keeps_the_order(logged_in: FakeSpotify) -> None:
    logged_in.reply("POST", "/v1/playlists/abc/items", 201, {"snapshot_id": "s"})
    uris = [f"spotify:track:{n}" for n in range(150)]
    ops.add_to_playlist("spotify:playlist:abc", uris, position=3)
    calls = logged_in.called("POST", "/v1/playlists/abc/items")
    assert [(len(each.json["uris"]), each.json["position"]) for each in calls] == [(100, 3), (50, 103)]


def test_removing_from_a_playlist_sends_items(logged_in: FakeSpotify) -> None:
    logged_in.reply("DELETE", "/v1/playlists/abc/items", 200, {"snapshot_id": "s"})
    ops.remove_from_playlist("abc", ["spotify:track:a"])
    assert logged_in.called("DELETE", "/v1/playlists/abc/items")[0].json == {"items": [{"uri": "spotify:track:a"}]}


def test_a_playlist_id_cannot_step_out_of_its_path(logged_in: FakeSpotify) -> None:
    logged_in.reply("GET", "/v1/playlists/a%3Fb/items", body={"items": []})
    ops.playlist_items("a?b")
    assert logged_in.called("GET", "/v1/playlists/a%3Fb/items")


def test_a_link_to_another_site_is_refused(logged_in: FakeSpotify) -> None:
    with pytest.raises(SpotifyError, match="Not a Spotify"):
        ops.play(["https://example.com/track/a"])


# The MCP server


def test_every_tool_is_served_with_its_hints(spotify: FakeSpotify) -> None:
    async def listed() -> dict[str, Any]:
        async with Client(build_server()) as session:
            return {tool.name: tool for tool in (await session.list_tools()).tools}

    tools = asyncio.run(listed())
    assert len(tools) == 26
    assert tools["search"].annotations.read_only_hint is True
    assert tools["pause"].annotations.read_only_hint is False
    assert tools["remove_from_playlist"].annotations.destructive_hint is True
    assert "tracks" in tools["search"].description
    assert "query" in tools["search"].input_schema["properties"]


def call_tool(name: str, arguments: dict[str, Any]) -> Any:
    async def called() -> Any:
        async with Client(build_server()) as session:
            return await session.call_tool(name, arguments)

    return asyncio.run(called())


def test_a_tool_answers_json_text(logged_in: FakeSpotify) -> None:
    logged_in.reply("GET", "/v1/search", body={"tracks": {"total": 1, "offset": 0, "items": [track()]}})
    result = call_tool("search", {"query": "song"})
    assert not result.is_error
    assert json.loads(result.content[0].text)["tracks"]["items"][0]["name"] == "Song"


def test_a_tool_answers_a_failure_in_words(spotify: FakeSpotify) -> None:
    result = call_tool("pause", {})
    assert result.is_error
    assert "isn't connected any more" in result.content[0].text
