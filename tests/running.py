"""A real hearth for tests, on a data folder of the test's own, answering on a thread of its own."""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import socket
import subprocess
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

import uvicorn

from hearth.web import KEPT_OPEN, Hearth, app, listening


class Answer:
    def __init__(self, status: int, body: bytes, headers: Mapping[str, str] | None = None) -> None:
        self.status = status
        self.body = body
        self.headers = headers or {}

    @property
    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def text(self) -> str:
        return self.body.decode()


class Running:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.at = root / "s"
        self.logins: dict[str, str] = {}
        loopback = socket.socket()
        loopback.bind(("127.0.0.1", 0))
        self.port = loopback.getsockname()[1]
        self.hearth = Hearth(root, self.at, url=f"http://127.0.0.1:{self.port}")
        self.hearth.app = app(self.hearth)
        config = uvicorn.Config(
            self.hearth.app, log_level="error", timeout_graceful_shutdown=1, timeout_keep_alive=KEPT_OPEN
        )
        self.server = uvicorn.Server(config)
        listens = [listening(self.at), loopback]
        self.thread = threading.Thread(target=lambda: asyncio.run(self.server.serve(sockets=listens)), daemon=True)
        self.thread.start()
        self.wait_until_up()

    def wait_until_up(self) -> None:
        import time

        for _ in range(500):
            if self.server.started:
                return
            time.sleep(0.01)
        msg = "hearth didn't start"
        raise RuntimeError(msg)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(5)

    @property
    def world(self):
        return self.hearth.world

    # Calls.

    def call(
        self, who: str | None, method: str, path: str, sent: Any = None, headers: dict[str, str] | None = None
    ) -> Answer:
        login = {} if who is None else {"Authorization": f"Bearer {self.logins[who]}"}
        body = sent if isinstance(sent, bytes | None) else json.dumps(sent).encode()
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        connection.request(method, path, body, {**login, **(headers or {})})
        answer = connection.getresponse()
        return Answer(answer.status, answer.read(), {k.lower(): v for k, v in answer.getheaders()})

    def get(self, who: str | None, path: str) -> Answer:
        return self.call(who, "GET", path)

    def post(self, who: str | None, path: str, /, **sent: Any) -> Answer:
        return self.call(who, "POST", path, sent)

    def ok(self, who: str, path: str, /, **sent: Any) -> Any:
        answer = self.post(who, path, **sent)
        assert answer.status == 200, answer.text
        return answer.json

    def bring(self, name: str, *, by: str | None = None, kind: str = "agent") -> int:
        """Someone here, with a login the test calls as them with."""
        if by is None:
            host = {"Authorization": f"Bearer {self.hearth.host_login.read_text()}"}
            made = self.call(None, "POST", "/host/invite", {"name": name, "kind": kind}, host).json
            opened = self.post(None, f"/in/{made['code']}").json
            self.logins[name] = opened["login"]
            return opened["account"]["id"]
        account = self.ok(by, "/accounts", name=name, kind=kind)
        self.logins[name] = self.ok(by, f"/accounts/{name}/logins")["login"]
        return account["id"]

    def say(self, who: str, circle: int | str, text: str, **more: Any) -> int:
        return self.ok(who, f"/circles/{quote(str(circle))}/messages", text=text, **more)["id"]

    def circle(self, who: str, name: str, *bring: str, is_open: bool = False) -> int:
        return self.ok(who, "/circles", name=name, open=is_open, bring=list(bring))["id"]

    # git, as someone does it from anywhere.

    def git(self, *args: str, cwd: Path, who: str | None = None, fails: bool = False) -> str:
        login = ["-c", f"http.extraHeader=Authorization: Bearer {self.logins[who]}"] if who else []
        env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            **{"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"},
            **{f"GIT_{r}_{f}": v for r in ("AUTHOR", "COMMITTER") for f, v in (("NAME", who or "t"), ("EMAIL", "t@t"))},
        }
        done = subprocess.run(["git", *login, *args], cwd=cwd, capture_output=True, text=True, env=env, check=False)
        assert (done.returncode != 0) == fails, done.stdout + done.stderr
        return done.stdout + done.stderr

    def clone(self, who: str, to: Path) -> Path:
        to.parent.mkdir(parents=True, exist_ok=True)
        self.git("clone", "-q", f"http://127.0.0.1:{self.port}/view.git", str(to), cwd=to.parent, who=who)
        return to

    def push(self, who: str, clone: Path, files: Mapping[str, str | None], said: str, *, fails: bool = False) -> str:
        for name, text in files.items():
            at = clone / name
            if text is None:
                at.unlink()
                continue
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_text(text)
        self.git("add", "-A", cwd=clone)
        self.git("commit", "-qm", said, cwd=clone, who=who)
        return self.git("push", "-q", "origin", "main", cwd=clone, who=who, fails=fails)
