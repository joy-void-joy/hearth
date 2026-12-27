"""MadeUpDiscord: hearth's Discord as its scenarios run it, so building hearth never reaches the live one.

It replaces `Discord` in every scenario, keeping all of it but what reaches
Discord:

- `api` answers as Discord would, from places made up for the scenario and
  what the bot has done there;
- `connect` opens no connection: what people do comes in as they do it.

People act on it by calls of their own, by them, as the live connection
brings them in: they write with `writes`, change what they wrote with
`changes`, and use `/spawn` with `spawns`.
"""

from collections.abc import AsyncIterator, Mapping, Sequence

import lup

from hearth.discord import (  # lup: ignore("a_module_imports_only_what_it_requires", why="MadeUpDiscord replaces Discord, its base, as `a_module_subclasses_a_module_only_to_replace_it` allows, but this rule exempts only what a module requires, is made of or implements, never the module it replaces")
    ChannelId,
    Discord,
    MessageId,
)


class MadeUpDiscord(Discord):
    """Discord, with what reaches Discord made up, for hearth's scenarios."""

    class Shown(lup.Model):
        """A place of the made-up Discord, and everything said there, oldest first."""

        place: Discord.Place
        messages: Sequence[Discord.Message] = ()

    shown: Mapping[ChannelId, Shown] = lup.Stored()
    """Every place of the made-up Discord, by its id."""

    @lup.deferred
    @lup.service
    @staticmethod
    async def api(
        requesting: Discord.Requesting, discord: lup.Secret
    ) -> Discord.Responded:
        """Answer as Discord would, from the made-up places and what the bot has done there, keeping what it writes, edits and opens. Nothing reaches the live Discord."""
        ...

    @lup.deferred
    @lup.on(lup.Starting)
    @lup.service
    @staticmethod
    async def connect(
        discord: lup.Secret, starting: lup.Starting
    ) -> AsyncIterator[None]:
        """Stay connected until the scenario ends, opening no connection. On connecting, do as the live connection does: say every place, and bring in everything said since the last message kept."""
        ...

    @lup.deferred
    @lup.request
    async def writes(
        self, call: lup.Call[Discord.Person | lup.Operator], writing: Discord.Writing
    ) -> MessageId:
        """Have the caller write in a place, at the scenario's time. It's kept there, and brought in through `heard`, by them."""
        ...

    @lup.deferred
    @lup.request
    async def changes(
        self, call: lup.Call[Discord.Person | lup.Operator], editing: Discord.Editing
    ) -> None:
        """Have the caller change a message of theirs, brought in through `edited`, by them."""
        ...

    @lup.deferred
    @lup.request
    async def spawns(
        self,
        call: lup.Call[Discord.Person | lup.Operator],
        spawning: Discord.Spawning,
    ) -> None:
        """Have the caller use `/spawn` in a place, brought in through `commanded`, by them."""
        ...
