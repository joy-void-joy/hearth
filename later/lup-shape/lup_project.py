"""hearth as its builders run it: what its users run, and lup's dev side. Only `lup` reads this file, so it imports `lup_dev` freely."""

from lup_dev.dev import Dev

from hearth import PROJECT as USERS

PROJECT = USERS.add(
    Dev(),
    why="hearth is built with lup: worktrees, review, the gate and scenarios",
)
"""hearth as its builders run it."""
