"""Logs someone in to Spotify, in two steps, so they can do it in a browser of their own, wherever that is.

`begin` prints an attempt, as JSON, with where they agree to it. `finish` reads it back on stdin, with the address
their browser landed on, and prints whose account it is. What went wrong is said on stderr, fit to show them.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from typing import Any

from wick.spotctl import client
from wick.spotctl import operations as ops
from wick.spotctl.client import SpotifyError


def finished(given: dict[str, str]) -> dict[str, Any]:
    address = given.pop("address")
    client.finish_login(client.Attempt(**given), address)
    try:
        me = ops.whoami()
    except SpotifyError:
        client.forget_session()  # Spotify won't let this app use it, so it's no use to anyone
        raise
    session = client.load_session()
    return {**me, "can_change": session is not None and session.can_change}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m wick.spotctl.login")
    steps = parser.add_subparsers(dest="step", required=True)
    begin = steps.add_parser("begin")
    begin.add_argument("--client-id", required=True)
    begin.add_argument("--redirect", required=True)
    begin.add_argument("--read-only", action="store_true")
    steps.add_parser("finish")
    args = parser.parse_args(argv)
    try:
        if args.step == "begin":
            told = asdict(client.begin_login(args.client_id, args.redirect, read_only=args.read_only))
        else:
            told = finished(json.load(sys.stdin))
    except SpotifyError as error:
        print(f"spotctl: {error}", file=sys.stderr)
        return 1
    print(json.dumps(told))
    return 0


if __name__ == "__main__":
    sys.exit(main())
