"""hearth as it runs for its users: lup's core and Hearth, started by `hearth`."""

import lup
from lup.core import Core
from lup.terminal import Terminal

from hearth.hearth import Hearth

PROJECT = lup.Project.of(Core(), Hearth(), name="hearth")
"""hearth as it runs: core, and every module Hearth is made of."""

main = Terminal.main(PROJECT)
"""What `hearth` runs."""
