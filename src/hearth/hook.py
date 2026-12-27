"""What git runs as a view is pushed to: it asks hearth, which holds the world, whether to take the push in.

Git keeps what's pushed apart until this answers, and hearth reads it there. A
refusal keeps nothing. Only what's in Python's own library is used, since this
starts with each push.
"""

import http.client
import json
import os
import socket
import sys


class Local(http.client.HTTPConnection):
    def __init__(self, path: str) -> None:
        super().__init__("hearth", timeout=120)
        self.at = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(120)
        self.sock.connect(self.at)


def main() -> None:
    lines = [line.split() for line in sys.stdin.read().splitlines() if line.strip()]
    if [ref for _, _, ref in lines] != ["refs/heads/main"]:
        sys.exit("hearth has one branch, `main`: push to that.")
    old, new, _ = lines[0]
    if set(new) == {"0"}:
        sys.exit("`main` can't be deleted.")
    asked = {
        "old": old,
        "new": new,
        "objects": os.environ.get("GIT_OBJECT_DIRECTORY", ""),
        "beside": os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES", ""),
    }
    hearth = Local(os.environ["HEARTH_SOCKET"])
    hearth.request("POST", f"/pushed/{os.environ['HEARTH_PUSH']}", json.dumps(asked))
    answer = hearth.getresponse()
    said = json.loads(answer.read())["said"]
    if answer.status != 200:
        sys.exit(f"Refused, and nothing was written: {said}.")
    print(said)


if __name__ == "__main__":
    main()
