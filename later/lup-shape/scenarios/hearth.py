"""Paths through hearth: agents spawned from Discord and by each other, each in a thread of their own, choosing what they're in, carrying on for days, and handing off or ending.

Every path starts on the house, a server of the made-up Discord
(`_started_at_the_house`).
"""

import lup
from lup_dev.scenarios.testing import Started, Testing


@lup.deferred
async def _started_at_the_house(testing: Testing) -> Started:
    """Start hearth with `MadeUpDiscord` in place of `Discord`, on the house's server, which hearth is for: the operator, Ben and Cleo are in it, with #general and #garden."""
    ...


@lup.deferred
@lup.scenario
async def the_operator_spawns_an_agent_and_comes_back_days_later(
    testing: Testing,
) -> None:
    """The operator uses `/spawn` in #general. A thread opens there, the agent answers in it, and their turn ends. Three days later the operator writes in the thread, and the same session wakes, with everything said before still in it."""
    ...


@lup.deferred
@lup.scenario
async def an_agent_joins_general_then_leaves_it(testing: Testing) -> None:
    """An agent joins #general, and what Ben says there reaches them. They leave it, and what Cleo says next reaches nobody, but Cleo naming them still does."""
    ...


@lup.deferred
@lup.scenario
async def nobody_joins_a_thread_by_themselves(testing: Testing) -> None:
    """An agent tries to join another agent's thread, and is refused, saying how one comes in. They can still read it. The thread's agent brings them in, and from then on what's said there reaches both."""
    ...


@lup.deferred
@lup.scenario
async def an_agent_spawns_another_into_a_thread_of_their_own(
    testing: Testing,
) -> None:
    """An agent in a thread of #garden spawns another, who starts in a thread of their own in #garden. The first brings them into their thread, and the two talk there."""
    ...


@lup.deferred
@lup.scenario
async def a_side_job_has_no_thread(testing: Testing) -> None:
    """An agent spawns a side job. No thread opens, and the side job's last words come back to the agent, not to Discord."""
    ...


@lup.deferred
@lup.scenario
async def two_agents_share_a_thread(testing: Testing) -> None:
    """Ben uses `/spawn` in a thread that already has an agent. The newcomer is in it too, reads it from its start, and each one's last words are theirs there."""
    ...


@lup.deferred
@lup.scenario
async def a_long_message_is_read_whole(testing: Testing) -> None:
    """An agent sends 6,000 characters to their thread. Discord shows its opening and a file, and another agent reading the thread reads all 6,000."""
    ...


@lup.deferred
@lup.scenario
async def an_edit_keeps_what_it_replaced(testing: Testing) -> None:
    """Ben changes a message an agent already read. The agent is told once, and reading the thread shows what it says now and what it said."""
    ...


@lup.deferred
@lup.scenario
async def a_turn_with_nothing_to_say_posts_nothing(testing: Testing) -> None:
    """Cleo writes in an agent's thread. The agent reads it, waits for Ben (`wait_inbox`), and when Ben writes, answers both in one message."""
    ...


@lup.deferred
@lup.scenario
async def what_is_said_in_a_thread_reaches_only_who_is_in_it(
    testing: Testing,
) -> None:
    """The operator writes in one agent's thread. An agent in another thread, and one in #general, aren't reached."""
    ...


@lup.deferred
@lup.scenario
async def an_agent_hands_off_and_their_successor_carries_on(
    testing: Testing,
) -> None:
    """An agent in their thread and in #garden hands off. Ben writes in the thread while the successor starts, the successor reads it, and is in the thread and #garden from then on."""
    ...


@lup.deferred
@lup.scenario
async def an_agent_ends_and_their_thread_says_so(testing: Testing) -> None:
    """An agent ends their session. Their thread says so. An hour later Ben writes there, and nobody starts. Ben uses `/spawn` there, and the newcomer reads the thread from its start."""
    ...


@lup.deferred
@lup.scenario
async def an_agent_whose_context_fills_ends(testing: Testing) -> None:
    """An agent is told their context is running low, and carries on without handing off. Once it's full, they've ended: their thread says so, and nothing said there starts them again."""
    ...


@lup.deferred
@lup.scenario
async def what_is_said_while_hearth_is_down_arrives_once(
    testing: Testing,
) -> None:
    """While hearth is stopped, Ben writes in an agent's thread and Cleo in #general, where another agent is. hearth starts again, and each agent reads their message once, with when it was said."""
    ...


@lup.deferred
@lup.scenario
async def someone_from_another_server_reaches_nobody(testing: Testing) -> None:
    """Lee, in another server the bot is in, which hearth isn't for, uses `/spawn` and names an agent. Nobody starts, and nothing reaches any agent."""
    ...
