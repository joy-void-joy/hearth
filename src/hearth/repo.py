"""Bare git repositories, as hearth writes them: the world, and each account's view of it.

Each is written with `git fast-import`, one commit a call, and read with
`ls-tree` and `cat-file`. hearth is the only one who writes them, but for what
a push brings into a view. (The way mcp_comm did it.)

Git runs with an environment of its own: the machine's settings have no
business in these commits, and what a hook is given for the push it's checking
must never reach a write to another repository.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

PLAIN, PROGRAM = "100644", "100755"

type Entry = tuple[str, str]
"""A file in a commit: its mode, and the id of what it holds."""
type Change = tuple[str, bytes] | None
"""What a file becomes: its mode and what it holds, or nothing, where it goes."""


def blob_id(data: bytes) -> str:
    """The id git gives these bytes, so files can be compared without writing any."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def clean_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return {**env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C", **(extra or {})}


def quoted(path: str) -> bytes:
    """A path as fast-import reads it, whatever characters are in it."""
    escaped = path.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'.encode()


class GitFailed(RuntimeError):
    pass


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path

    def git(self, *args: str, data: bytes | None = None, env: Mapping[str, str] | None = None) -> bytes:
        done = subprocess.run(
            ["git", *args], cwd=self.path, input=data, capture_output=True, check=False, env=clean_env(env)
        )
        if done.returncode != 0:
            msg = f"git {' '.join(args[:3])}: {done.stderr.decode(errors='replace').strip()}"
            raise GitFailed(msg)
        return done.stdout

    @property
    def exists(self) -> bool:
        return (self.path / "HEAD").exists()

    def ensure(self, config: Mapping[str, str] | None = None) -> None:
        if self.exists:
            return
        self.path.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "--bare", "-b", "main")
        for key, value in {"gc.autoDetach": "false", **(config or {})}.items():
            self.git("config", key, value)

    def head(self) -> str | None:
        try:
            return self.git("rev-parse", "-q", "--verify", "refs/heads/main^{commit}").decode().strip() or None
        except GitFailed:
            return None

    def entries(self, commit: str | None, env: Mapping[str, str] | None = None) -> dict[str, Entry]:
        """Every file at a commit, but links and submodules, which hearth never keeps."""
        if commit is None:
            return {}
        found: dict[str, Entry] = {}
        for line in self.git("ls-tree", "-r", "-z", "--full-tree", commit, env=env).split(b"\0"):
            if not line:
                continue
            meta, _, path = line.partition(b"\t")
            mode, kind, blob = meta.decode().split()
            if kind == "blob":
                found[path.decode(errors="surrogateescape")] = (mode, blob)
        return found

    def blobs(self, ids: list[str], env: Mapping[str, str] | None = None) -> dict[str, bytes]:
        """What each of these ids holds."""
        wanted = list(dict.fromkeys(ids))
        if not wanted:
            return {}
        out = self.git("cat-file", "--batch", data="".join(f"{i}\n" for i in wanted).encode(), env=env)
        found, at = {}, 0
        for each in wanted:
            end = out.index(b"\n", at)
            header = out[at:end].split()
            if len(header) != 3:
                msg = f"git has no {each}"
                raise GitFailed(msg)
            size = int(header[2])
            found[each] = out[end + 1 : end + 1 + size]
            at = end + 1 + size + 1
        return found

    def changed(self, old: str, new: str, env: Mapping[str, str] | None = None) -> dict[str, tuple[Entry, Entry]]:
        """The files that differ between two commits, each as it was and as it is: an id of zeros where it isn't there."""
        raw = self.git("diff-tree", "-r", "-z", "--no-renames", old, new, env=env).split(b"\0")
        found: dict[str, tuple[Entry, Entry]] = {}
        for meta, path in zip(raw[0::2], raw[1::2], strict=False):
            old_mode, new_mode, old_id, new_id, _ = meta.decode().removeprefix(":").split()
            found[path.decode(errors="surrogateescape")] = ((old_mode, old_id), (new_mode, new_id))
        return found

    def commit(self, changes: Mapping[str, Change], message: str, *, author: str, at: int, parent: str | None) -> str:
        """Write files in one commit on `main`, over `parent`, or take away those that go. Return its id."""
        words = message.encode()
        who = author.replace("<", "").replace(">", "").replace("\n", " ") or "someone"
        stream = [
            b"commit refs/heads/main\n",
            f"author {who} <{who}@hearth> {at} +0000\n".encode(),
            f"committer hearth <hearth@hearth> {at} +0000\n".encode(),
            b"data %d\n" % len(words),
            words,
            b"\n",
        ]
        if parent is not None:
            stream.append(f"from {parent}\n".encode())
        for path, change in sorted(changes.items()):
            if change is None:
                stream.append(b"D " + quoted(path) + b"\n")
            else:
                mode, data = change
                stream += [f"M {mode} inline ".encode(), quoted(path), b"\ndata %d\n" % len(data), data, b"\n"]
        self.git("fast-import", "--quiet", data=b"".join(stream))
        head = self.head()
        assert head is not None
        return head
