"""Spotify login (PKCE), the saved session, and authenticated Web API calls."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

ACCOUNTS_URL = "https://accounts.spotify.com"
API_URL = "https://api.spotify.com/v1"

# Spotify refuses `localhost` as a redirect URI, so this has to be the IP literal.
# Nothing of ours answers there: whoever logs in does it in a browser of their own, and gives back the address it led to.
REDIRECT_URI = "http://127.0.0.1:8899/callback"

SCOPES = (
    "user-read-playback-state",
    "user-modify-playback-state",
    "user-read-currently-playing",
    "user-read-recently-played",
    "user-top-read",
    "user-library-read",
    "user-library-modify",
    "playlist-read-private",
    "playlist-read-collaborative",
    "playlist-modify-private",
    "playlist-modify-public",
)

READ_SCOPES = tuple(scope for scope in SCOPES if "modify" not in scope)
"""What a login that only looks asks for: Spotify itself then refuses it anything else."""

REQUEST_TIMEOUT_SECONDS = 20
REFRESH_MARGIN_SECONDS = 60
LONGEST_RATE_LIMIT_WAIT_SECONDS = 10

REASON_MESSAGES = {
    "NO_ACTIVE_DEVICE": (
        "No active Spotify device. Open Spotify on a device (phone, desktop or "
        "open.spotify.com), or pick one from the list of devices."
    ),
    "PREMIUM_REQUIRED": "This needs Spotify Premium.",
}

WHOSE = os.environ.get("SPOTIFY_WHOSE", "someone")
"""Whose account this is, who lent it to whoever uses this."""


class SpotifyError(Exception):
    """A failure with a message fit to show as it is."""


class NotLoggedIn(SpotifyError):
    """There is no usable login: whoever's it was took it back, or it ran out."""


@dataclass
class Session:
    client_id: str
    access_token: str
    refresh_token: str
    expires_at: float
    scope: str = ""

    @property
    def can_change(self) -> bool:
        """Whether it was given leave to play and change things, and not only to look."""
        return not self.scope or "modify" in self.scope


def not_logged_in() -> NotLoggedIn:
    return NotLoggedIn(f"{WHOSE}'s Spotify isn't connected any more.")


def _config_dir() -> Path:
    return Path(os.environ["SPOTIFY_FOLDER"])


def session_path() -> Path:
    return _config_dir() / "session.json"


def load_session() -> Session | None:
    try:
        return Session(**json.loads(session_path().read_text()))
    except FileNotFoundError:
        return None


def _save_session(session: Session) -> None:
    """Write the session readable only by this user, replacing the old one atomically."""
    path = session_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as file:
        json.dump(asdict(session), file)
    os.replace(temporary, path)


def forget_session() -> bool:
    """Delete the saved session, saying whether there was one."""
    path = session_path()
    existed = path.exists()
    path.unlink(missing_ok=True)
    return existed


def _json_body(response: HTTPError) -> dict[str, Any]:
    try:
        body = json.loads(response.read())
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _token_request(fields: dict[str, str]) -> dict[str, Any]:
    request = Request(
        f"{ACCOUNTS_URL}/api/token",
        data=urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            return json.load(response)
    except HTTPError as error:
        body = _json_body(error)
        if body.get("error") == "invalid_grant":
            raise not_logged_in() from error
        detail = body.get("error_description") or body.get("error") or error.code
        raise SpotifyError(f"Spotify refused the token request: {detail}") from error
    except URLError as error:
        raise SpotifyError(f"Can't reach Spotify: {error.reason}") from error


def _session_from(tokens: dict[str, Any], client_id: str, refresh_token: str = "") -> Session:
    """Build a session from a token response, which may not carry a new refresh token."""
    return Session(
        client_id=client_id,
        access_token=tokens["access_token"],
        refresh_token=tokens.get("refresh_token") or refresh_token,
        expires_at=time.time() + tokens["expires_in"],
        scope=tokens.get("scope", ""),
    )


@contextmanager
def _refresh_lock() -> Iterator[None]:
    """Hold off other processes, since Spotify may rotate the refresh token on each use."""
    _config_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(_config_dir() / "session.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _refreshed(stale_access_token: str) -> Session:
    """Replace an access token, unless another process already did."""
    with _refresh_lock():
        session = load_session()
        if session is None:
            raise not_logged_in()
        if session.access_token != stale_access_token:
            return session
        tokens = _token_request(
            {
                "grant_type": "refresh_token",
                "refresh_token": session.refresh_token,
                "client_id": session.client_id,
            }
        )
        updated = _session_from(tokens, session.client_id, session.refresh_token)
        _save_session(updated)
        return updated


def _current_session() -> Session:
    # Read on every call: a long-running MCP server has to see a login or a
    # refresh that another process wrote.
    session = load_session()
    if session is None:
        raise not_logged_in()
    if session.expires_at > time.time() + REFRESH_MARGIN_SECONDS:
        return session
    return _refreshed(session.access_token)


def _api_error(error: HTTPError) -> SpotifyError:
    details = _json_body(error).get("error")
    if not isinstance(details, dict):
        details = {"message": details}
    known = REASON_MESSAGES.get(str(details.get("reason")))
    if known:
        return SpotifyError(known)
    message = details.get("message") or error.reason
    if error.code == 403 and "not registered" in str(message).lower():
        return SpotifyError(
            "Spotify doesn't let this account use this app yet: whoever made the app adds it, by its email, under User "
            "Management in Spotify's developer dashboard."
        )
    if error.code == 403 and "scope" in str(message).lower():
        return SpotifyError(f"{message}. {WHOSE} connected it without that.")
    return SpotifyError(f"Spotify API error {error.code}: {message}")


def call(
    method: str,
    path: str,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
) -> Any:
    """Call the Web API, returning its JSON, or None for an empty or non-JSON answer."""
    session = _current_session()
    url = f"{API_URL}{path}"
    if params:
        url = f"{url}?{urlencode(params)}"
    data = None if body is None else json.dumps(body).encode()
    headers = {} if data is None else {"Content-Type": "application/json"}
    refreshed = False
    waited = False
    while True:
        request = Request(
            url,
            data=data,
            method=method,
            headers={**headers, "Authorization": f"Bearer {session.access_token}"},
        )
        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                raw = response.read()
        except HTTPError as error:
            if error.code == 401 and not refreshed:
                session = _refreshed(session.access_token)
                refreshed = True
                continue
            if error.code == 429 and not waited:
                wait = int(error.headers.get("Retry-After", "1"))
                if wait <= LONGEST_RATE_LIMIT_WAIT_SECONDS:
                    time.sleep(wait)
                    waited = True
                    continue
                raise SpotifyError(f"Spotify is rate limiting this app for {wait} s.") from error
            raise _api_error(error) from error
        except URLError as error:
            raise SpotifyError(f"Can't reach Spotify: {error.reason}") from error
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            return None


@dataclass(frozen=True)
class Attempt:
    """A login begun: where they agree to it, and what proves it's the same one that ends it."""

    client_id: str
    verifier: str
    state: str
    url: str


def begin_login(client_id: str, *, read_only: bool) -> Attempt:
    """Begin a login through a Spotify app, by its client ID."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    state = secrets.token_urlsafe(16)
    query = urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "code_challenge_method": "S256",
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
            "state": state,
            "scope": " ".join(READ_SCOPES if read_only else SCOPES),
        }
    )
    return Attempt(client_id, verifier, state, f"{ACCOUNTS_URL}/authorize?{query}")


def _redeem(attempt: Attempt, code: str) -> None:
    tokens = _token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": attempt.client_id,
            "code_verifier": attempt.verifier,
        }
    )
    _save_session(_session_from(tokens, attempt.client_id))


def finish_login(attempt: Attempt, address: str) -> None:
    """End a login with the address the browser landed on, whether or not a page was there to answer it."""
    parts = urlsplit(address.strip().strip("<>"))
    query = parse_qs(parts.query)
    if parts.path != "/callback" or not ({"code", "error"} & query.keys()):
        raise SpotifyError(
            f"That isn't the address Spotify sent you to: it begins with {REDIRECT_URI}?code=, and the page there doesn't load."
        )
    if not secrets.compare_digest(query.get("state", [""])[0].encode(), attempt.state.encode()):
        raise SpotifyError(
            "That address is from another login. Open the newest link, and give the address it leads to."
        )
    if "code" not in query:
        raise SpotifyError(f"Spotify login failed: {query['error'][0]}.")
    _redeem(attempt, query["code"][0])
