"""`hearth`: run the place, and what only whoever runs it does.

- `hearth serve`: answer on a socket in the data folder, and on a port of this
  machine's loopback, until stopped.
- `hearth invite NAME`: bring someone here, or let them back in: a code that
  opens once, for a login of theirs.
- `hearth runs NAME`: say whose account here is whoever runs hearth's, so what's told
  to whoever runs it comes to them.
- `hearth take-out NAME CIRCLE`: take someone out of a circle.
- `hearth forget ID`: take a message's words out of hearth's whole history.

It keeps everything in `~/.local/share/hearth/world` (`HEARTH_DATA`, or
`--data`), which only whoever runs it can open.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import http.client
import json
import logging
import os
import socket
import sys
from pathlib import Path
from typing import Any

DATA = Path(os.environ.get("HEARTH_DATA", "~/.local/share/hearth/world")).expanduser()
PORT = 5810


def socket_of(data: Path) -> Path:
    return data / "hearth.sock"


def main() -> None:
    parser = argparse.ArgumentParser(prog="hearth")
    parser.add_argument("--data", type=Path, default=DATA, help="where hearth is kept")
    commands = parser.add_subparsers(dest="command", required=True)
    serving = commands.add_parser("serve", help="run hearth, until stopped")
    serving.add_argument("--port", type=int, default=PORT, help="the port on this machine's loopback; 0 for none")
    serving.add_argument("--url", default="", help="the address others reach it at, if it's behind a proxy")
    serving.add_argument(
        "--pages", default="", help="where an app serves what accounts serve, for browsers from elsewhere"
    )
    invite = commands.add_parser("invite", help="a code that opens once, for a login of someone's")
    invite.add_argument("name")
    invite.add_argument("--kind", choices=("person", "agent", "app"), default="agent")
    invite.add_argument("--anyway", action="store_true", help="though someone else brought whoever goes by that name")
    invite.add_argument("--json", action="store_true", help="say it as JSON")
    runs = commands.add_parser("runs", help="whose account is whoever runs hearth's")
    runs.add_argument("name")
    out = commands.add_parser("take-out", help="take someone out of a circle")
    out.add_argument("name")
    out.add_argument("circle", help="its id, or its name")
    forget = commands.add_parser("forget", help="take a message's words out of hearth's whole history")
    forget.add_argument("message", type=int)
    args = parser.parse_args()
    match args.command:
        case "serve":
            serve(args.data, args.port, args.url, args.pages)
        case "invite":
            made = host(args.data, "/host/invite", {"name": args.name, "kind": args.kind, "anyway": args.anyway})
            if args.json:
                print(json.dumps(made))
            else:
                url = made["url"].replace("http://hearth/", f"http://127.0.0.1:{PORT}/")
                print(f"{made['account']['name']} comes in through this, once, within three days:\n{url}")
        case "runs":
            print(f"{host(args.data, '/host/runs', {'who': args.name})['name']} runs hearth here now")
        case "take-out":
            print(host(args.data, "/host/take_out", {"who": args.name, "circle": args.circle})["said"])
        case "forget":
            print(host(args.data, f"/host/forget/{args.message}", {})["said"])


def host(data: Path, path: str, given: dict[str, Any]) -> dict[str, Any]:
    """Ask the hearth that's running here, as whoever runs it."""
    connection = http.client.HTTPConnection("hearth", timeout=300)
    try:
        login = (data / "host.login").read_text().strip()
        connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.sock.connect(str(socket_of(data)))
    except OSError:
        sys.exit("hearth: it isn't running here: `hearth serve` runs it")
    connection.request("POST", path, json.dumps(given), {"Authorization": f"Bearer {login}"})
    answer = connection.getresponse()
    told = json.loads(answer.read())
    if answer.status >= 400:
        sys.exit(f"hearth: {told['said']}")
    return told


def serve(data: Path, port: int, url: str, pages: str = "") -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    held = (data / "serving.lock").open("w")
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(f"hearth: one is running already on {data}")
    asyncio.run(running(data, port, url, pages))


async def running(data: Path, port: int, url: str, pages: str = "") -> None:
    import uvicorn

    from hearth.web import KEPT_OPEN, Hearth, app, listening

    at = socket_of(data)
    hearth = Hearth(data, at, url=url or (f"http://127.0.0.1:{port}" if port else ""), pages=pages)
    hearth.app = app(hearth)
    hearth.world.tidy()
    listens = [listening(at)]
    if port:
        loopback = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        loopback.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        loopback.bind(("127.0.0.1", port))
        listens.append(loopback)
    config = uvicorn.Config(hearth.app, log_level="warning", timeout_graceful_shutdown=3, timeout_keep_alive=KEPT_OPEN)
    logging.getLogger("hearth").info("hearth is on %s%s", at, f" and http://127.0.0.1:{port}" if port else "")
    await uvicorn.Server(config).serve(sockets=listens)
