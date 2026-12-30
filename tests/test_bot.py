"""What Discord shows of who's awake, and saying something to one of them: with a made-up Discord, never connected."""

from __future__ import annotations

import itertools
from typing import Any
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from test_conversations import SESSION, lines
from test_hub import BEN, CLEO, call, hub, ids, messages, posted, said, spawn  # noqa: F401 - `hub` is a fixture

from wick.agent import Runner
from wick.bot import (
    ASLEEP,
    AWAKE,
    IN_A_TURN,
    STATUS_AT_LEAST_APART,
    Bot,
    MayQuote,
    TakeBack,
    board_of,
    laid_out,
    place_of,
)
from wick.codex import CodexRunner
from wick.hub import STATUS_LIMIT, Hub, status_of
from wick.models import Model, of_claude, of_codex
from wick.store import Place, Someone, Store
from wick.tools import Refused


def wake(hub: Hub, agent_id: int) -> None:  # noqa: F811
    """Have an agent awake, between turns."""
    hub.runners[agent_id].client = object()


@pytest.fixture
def bot(hub: Hub) -> Bot:  # noqa: F811
    made = Bot(hub.config, hub.store, hub.hearth)
    made.hub = hub
    made.change_presence = AsyncMock()
    return made


def used(
    *, kind: type = discord.TextChannel, place: int = 10, server: int = 1, may_write: bool = True
) -> tuple[Any, Any]:
    """Someone using a command in a place, and what answers them."""
    channel = Mock(spec=kind, id=place, guild=Mock(id=server), parent_id=20, type=discord.ChannelType.public_thread)
    channel.name = "somewhere"
    user = Mock(id=BEN.id, display_name=BEN.display, display_avatar=Mock(url="https://cdn.example/ben.png"))
    user.name = BEN.handle
    interaction = Mock(
        guild_id=server,
        channel=channel,
        channel_id=place,
        user=user,
        permissions=discord.Permissions(send_messages=may_write, send_messages_in_threads=may_write),
        response=Mock(send_message=AsyncMock(), defer=AsyncMock()),
        followup=Mock(send=AsyncMock()),
        delete_original_response=AsyncMock(),
    )
    return interaction, interaction.response.send_message


async def mention(bot: Bot, interaction: Any, agent: str, message: str) -> None:
    command: Any = bot.tree.get_command("mention")
    await command.callback(interaction, agent, message)


async def offered(bot: Bot, interaction: Any, typed: str) -> list[tuple[str, str]]:
    command: Any = bot.tree.get_command("mention")
    return [(c.name, c.value) for c in await command._params["agent"].autocomplete(interaction, typed)]


# The bot's status.


def test_the_status_names_who_is_awake_first_and_fits() -> None:
    assert status_of([], []) == "no agents yet"
    assert status_of(["ada"], []) == "awake: ada"
    assert status_of(["ada", "kit"], ["rowan"]) == "awake: ada, kit · asleep: rowan"
    many = [f"someone-{n}" for n in range(40)]
    assert status_of(["ada"], many) == "awake: ada · 40 asleep"
    longest = [f"{n:032}" for n in range(40)]
    for awake, asleep in ((many, many), (many, []), ([], many), (longest, longest), ([], longest)):
        status = status_of(awake, asleep)
        assert len(status) <= STATUS_LIMIT and " more" in status
    assert status_of(many, many).endswith(" · 40 asleep")


async def test_the_status_changes_only_as_who_is_awake_does_and_seldom_enough_for_discord(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada")
    await spawn(bot.hub, name="kit")
    await bot.show_who()
    await bot.show_who()
    wake(bot.hub, ada)
    await bot.show_who()  # too soon after the last change: it waits for the next look
    bot.status_changed_at -= STATUS_AT_LEAST_APART
    await bot.show_who()
    bot.hub.runners[ada].in_turn = True
    bot.status_changed_at -= STATUS_AT_LEAST_APART
    await bot.show_who()
    shown = [(c.kwargs["activity"].name, c.kwargs["status"]) for c in bot.change_presence.await_args_list]  # type: ignore[attr-defined]
    assert shown == [
        ("asleep: ada, kit", discord.Status.idle),
        ("awake: ada · asleep: kit", discord.Status.online),
        ("writing: ada · asleep: kit", discord.Status.online),
    ]


async def test_a_status_that_couldnt_be_shown_is_shown_on_the_next_look(bot: Bot) -> None:
    bot.change_presence.side_effect = [ConnectionError, None]  # type: ignore[attr-defined]
    with pytest.raises(ConnectionError):
        await bot.show_who()
    await bot.show_who()
    assert bot.change_presence.await_count == 2  # type: ignore[attr-defined]


async def test_whoever_has_ended_isnt_shown_nor_a_successor_still_waiting(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    kit = await spawn(hub, name="kit")
    await hub.ended(kit, "they chose to", handed_to=None)
    await hub.hand_off(ada, "carry on")
    assert [(agent.name, doing) for agent, doing in hub.present()] == [("ada", "asleep")]
    assert [name for name, _ in hub.to_mention("", 21)] == ["ada"]


# A role by each agent's name.


class MadeUpGuild:
    """A server and its roles. `knows` is what discord.py has heard of, which a role just made isn't in yet."""

    def __init__(self, *, may: bool = True) -> None:
        self.ids = itertools.count(1586560327422840900)  # as long as Discord's, since discord.py reads no shorter one
        self.name, self.unavailable = "home", False
        self.me = Mock(guild_permissions=discord.Permissions(manage_roles=may))
        self.roles: dict[int, Any] = {}
        self.knows: set[int] = set()
        self.done: list[tuple[str, str]] = []
        self.add("moderators")
        self.done.clear()

    def add(self, name: str, colour: discord.Colour | None = None) -> Any:
        role = Mock(id=next(self.ids), colour=colour)
        role.name = name

        async def edit(*, name: str, colour: discord.Colour) -> None:
            self.done.append(("edit", name))
            role.name, role.colour = name, colour

        async def delete(*, reason: str) -> None:
            self.done.append(("delete", role.name))
            del self.roles[role.id]

        role.edit, role.delete = edit, delete
        self.roles[role.id] = role
        self.done.append(("create", name))
        return role

    async def create_role(self, *, name: str, colour: discord.Colour, **rest: Any) -> Any:
        assert rest["mentionable"] and rest["permissions"] == discord.Permissions.none()
        return self.add(name, colour)

    def get_role(self, role_id: int) -> Any:
        return self.roles.get(role_id) if role_id in self.knows else None

    async def fetch_role(self, role_id: int) -> Any:
        if role_id not in self.roles:
            raise discord.NotFound(Mock(status=404, reason="Not Found"), "Unknown Role")
        return self.roles[role_id]

    def shown(self) -> list[tuple[str, Any]]:
        return [(r.name, r.colour) for r in self.roles.values()]


def in_server(bot: Bot, monkeypatch: pytest.MonkeyPatch, **how: Any) -> MadeUpGuild:
    guild = MadeUpGuild(**how)
    monkeypatch.setattr(bot, "get_guild", lambda server: guild if server == 1 else None)
    return guild


async def test_each_agent_has_one_role_that_follows_them(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    guild = in_server(bot, monkeypatch)
    ada = await spawn(bot.hub, name="ada")
    kit = await spawn(bot.hub, name="kit")
    await bot.show_roles()
    await bot.show_roles()  # before discord.py has heard of them: none is made twice
    assert guild.done == [("create", "ada"), ("create", "kit")]
    guild.knows = set(guild.roles)
    wake(bot.hub, ada)
    await bot.hub.rename(kit, "moss")
    await bot.show_roles()
    assert guild.shown() == [("moderators", None), ("ada", AWAKE), ("moss", ASLEEP)]
    await bot.hub.ended(kit, "they chose to", handed_to=None)
    guild.done.clear()
    await bot.show_roles()
    await bot.show_roles()
    assert guild.done == [("delete", "moss")]
    assert guild.shown() == [("moderators", None), ("ada", AWAKE)]


async def test_roles_hearth_didnt_make_are_left_alone(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    guild = in_server(bot, monkeypatch)
    ada = await spawn(bot.hub, name="moderators")
    await bot.show_roles()
    await bot.hub.ended(ada, "they chose to", handed_to=None)
    await bot.show_roles()
    assert guild.shown() == [("moderators", None)]
    assert guild.done == [("create", "moderators"), ("delete", "moderators")]


async def test_a_role_someone_deleted_is_made_again(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    guild = in_server(bot, monkeypatch)
    await spawn(bot.hub, name="ada")
    await bot.show_roles()
    del guild.roles[next(iter(bot.store.roles_in(1)))]
    await bot.show_roles()
    assert [name for name, _ in guild.shown()] == ["moderators", "ada"] and len(bot.store.roles_in(1)) == 1


async def test_without_the_permission_no_role_is_made(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    guild = in_server(bot, monkeypatch, may=False)
    await spawn(bot.hub, name="ada")
    await bot.show_roles()
    assert guild.done == []
    guild.me.guild_permissions = discord.Permissions(manage_roles=True)
    await bot.show_roles()
    assert guild.done == [("create", "ada")]


async def test_naming_a_role_reaches_its_agent_by_the_name_they_go_by_now(
    bot: Bot, monkeypatch: pytest.MonkeyPatch
) -> None:
    guild = in_server(bot, monkeypatch)
    ada = await spawn(bot.hub, name="ada")
    await bot.show_roles()
    (role_id,) = bot.store.roles_in(1)
    guild.knows = {role_id}
    clean: Any = discord.Message.clean_content
    for message_id, name in ((501, "ada"), (502, "rowan")):
        if name != "ada":
            await bot.hub.rename(ada, name)
        heard = Mock(
            id=message_id,
            content=f"<@&{role_id}> are you there?",
            guild=guild,
            mentions=[],
            role_mentions=[guild.roles[role_id]],
            author=used()[0].user,
            channel=Mock(id=10),
            created_at=discord.utils.utcnow(),
            reference=None,
            attachments=[],
        )
        heard.clean_content = clean.function(heard)
        assert heard.clean_content == "@ada are you there?"  # as discord.py has it: the role isn't renamed yet
        await bot.hub.heard(await bot.message_of(heard))
        assert messages(bot.hub, ada)[-1] == f"@{name} are you there?"


# Boards.


async def board(bot: Bot, interaction: Any) -> None:
    command: Any = bot.tree.get_command("board")
    await command.callback(interaction)


def words(view: discord.ui.LayoutView) -> str:
    return "\n".join(i.content for i in view.walk_children() if isinstance(i, discord.ui.TextDisplay))


async def test_a_board_says_who_is_awake_and_fits(bot: Bot) -> None:
    assert board_of([]) == [("### Nobody's awake", ASLEEP)]
    ada = await spawn(bot.hub, name="ada")
    await spawn(bot.hub, name="kit_the_2nd")
    wake(bot.hub, ada)
    awake, asleep = board_of(bot.hub.present())
    assert awake == ("### Awake\n🟢 **ada** · m", AWAKE)
    assert "💤 **kit\\_the\\_2nd** · m" in asleep[0] and asleep[1] == ASLEEP
    await bot.hub.describe(ada, "I count *bees*, " + "slowly " * 20)
    awake, _ = board_of(bot.hub.present(), bot.hub.abouts)
    assert awake[0].startswith("### Awake\n🟢 **ada** · m · I count \\*bees\\*, slowly") and awake[0].endswith("…")
    many = [
        (Mock(model="claude-opus-5-6-20261101", context_used=999_999, context_size=1_000_000), doing)
        for doing in ("in a turn", "asleep")
        for _ in range(60)
    ]
    for n, (agent, _) in enumerate(many):
        agent.name, agent.id = f"{n:032}", n
    view = laid_out(board_of(many, dict.fromkeys(range(120), "x" * 500)))
    assert len(words(view)) <= 4000 and words(view).count("and 40 more") == 2
    for agent, _ in many:
        agent.came_as = "successor"
    view = laid_out(board_of(many, dict.fromkeys(range(120), "x" * 500), dict.fromkeys(range(120), "_" * 32)))
    assert len(words(view)) <= 4000 and words(view).count("and 40 more") == 2
    few = laid_out(board_of(many[:2], dict.fromkeys(range(2), "x" * 500), dict.fromkeys(range(2), "_" * 32)))
    assert words(few).count("handed off to them") == 2 and "x" * 20 in words(few)


def test_a_board_has_those_in_a_turn_on_a_card_of_their_own_and_still_fits() -> None:
    def some(doing: str, count: int = 1, *, named: str = "") -> list[tuple[Any, str]]:
        found = []
        for n in range(count):
            agent = Mock(id=n, model="claude-opus-5-6-20261101", context_used=999_999, context_size=1_000_000)
            agent.name = f"{n:02}{named or doing}"
            found.append((agent, doing))
        return found

    def titles(present: list[tuple[Any, str]]) -> list[tuple[str, discord.Colour]]:
        return [(text.split("\n")[0], colour) for text, colour in board_of(present)]

    turn, awake, asleep = some("in a turn"), some("awake"), some("asleep")
    in_a_turn = ("### In a turn", IN_A_TURN)
    assert titles([*asleep, *awake, *turn]) == [in_a_turn, ("### Awake", AWAKE), ("### Asleep", ASLEEP)]
    assert titles([*asleep, *turn]) == [in_a_turn, ("### Asleep", ASLEEP)]  # and never that nobody's awake
    assert titles(asleep) == [("### Nobody's awake", ASLEEP), ("### Asleep", ASLEEP)]
    assert "🔵 **00in a turn**" in board_of(turn)[0][0]
    many = [each for doing in ("in a turn", "awake", "asleep") for each in some(doing, 60, named="_" * 30)]
    view = words(laid_out(board_of(many)))
    assert len(view) <= 4000 and view.count("and 50 more") == 3


async def test_a_board_never_says_how_full_anyones_context_is(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada")
    kit = await spawn(bot.hub, name="kit")
    wake(bot.hub, ada)
    await bot.hub.runner(ada).mind_the_context(84_000, 200_000, (50_000, 20_000))
    awake, asleep = bot.board_now()
    assert awake[0] == "### Awake\n🟢 **ada** · m"  # theirs to know, through `context`
    assert asleep[0].startswith("### Asleep\n💤 **kit** · m\n")
    await bot.hub.runner(kit).mind_the_context(195_000, 200_000, (50_000, 20_000))  # kept as it fills, which ends them
    agent = bot.store.agent(kit)
    assert agent is not None and (agent.context_used, agent.context_size) == (195_000, 200_000)


async def test_a_board_says_which_agent_started_whom_but_not_where(
    bot: Bot,
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def line(name: str) -> str:
        (found,) = [each for text, _ in bot.board_now() for each in text.split("\n") if f"**{name}**" in each]
        return found

    ada = await spawn(hub, name="ada")  # a person started them: they know
    await call(hub, ada, "spawn", place="10", name="kit")
    hub.store.update_agent(ada, session="s")
    monkeypatch.setattr("wick.room.fork_session", lambda *a, **k: True)
    await call(hub, ada, "spawn", place="21", name="lo", fork=True)
    assert line("ada") == "💤 **ada** · m"
    assert line("kit") == "💤 **kit** · m · started by ada"
    assert line("lo") == "💤 **lo** · m · forked from ada"
    successor = await hub.hand_off(ada, "carry on")
    assert "ada-2" not in str(bot.board_now())  # not here until their turn is over
    await hub.ended(ada, "they handed off", handed_to=successor.id)
    assert line("ada-2") == "💤 **ada-2** · m · ada handed off to them"
    await call(hub, successor.id, "carry_on")
    assert line("ada") == "💤 **ada** · m · an earlier ada handed off to them"
    assert "general" not in str(bot.board_now()) and "Tomatoes" not in str(bot.board_now())


async def test_a_board_is_kept_current_until_its_deleted(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    ada = await spawn(bot.hub, name="ada")
    here, _ = used(place=10)
    first, second = Mock(edit=AsyncMock(), delete=AsyncMock()), Mock(edit=AsyncMock(), delete=AsyncMock())
    here.channel.send = AsyncMock(side_effect=[Mock(id=71), Mock(id=72)])
    here.channel.get_partial_message = lambda message: {71: first, 72: second}[message]
    monkeypatch.setattr(bot, "channel", AsyncMock(return_value=here.channel))
    await board(bot, here)
    await bot.show_boards()
    first.edit.assert_not_awaited()
    wake(bot.hub, ada)
    await bot.show_boards()
    await bot.show_boards()
    first.edit.assert_awaited_once()
    assert "🟢 **ada**" in words(first.edit.await_args.kwargs["view"])
    await board(bot, here)
    first.delete.assert_awaited_once()
    assert bot.store.boards() == {10: 72}
    bot.hub.runners[ada].in_turn = True
    second.edit.side_effect = discord.NotFound(Mock(status=404, reason="Not Found"), "Unknown Message")
    await bot.show_boards()
    assert bot.store.boards() == {}


# `/mention`.


async def test_mention_offers_whoever_is_awake_then_whoever_is_here(bot: Bot) -> None:
    await spawn(bot.hub, name="ada", place=22)
    await spawn(bot.hub, name="kit")
    rowan = await spawn(bot.hub, name="rowan")
    wake(bot.hub, rowan)
    here, _ = used(place=21)
    assert await offered(bot, here, "") == [
        ("rowan: awake, here", "rowan"),
        ("kit: asleep, here", "kit"),
        ("ada: asleep", "ada"),
    ]
    bot.hub.runners[rowan].in_turn = True
    assert await offered(bot, here, "@RO") == [("rowan: in a turn, here", "rowan")]
    elsewhere, _ = used(server=2)
    assert await offered(bot, elsewhere, "") == []


async def test_mention_offers_no_more_than_discord_takes(bot: Bot) -> None:
    for n in range(27):
        await spawn(bot.hub, name=f"someone-{n}")
    here, _ = used()
    assert len(await offered(bot, here, "")) == 25


async def test_mention_reaches_them_as_their_name_would_under_the_persons_own(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada")
    kit = await spawn(bot.hub, name="kit")
    woken = bot.hub.runners[ada].wakes  # type: ignore[attr-defined]
    here, _ = used(place=10)
    await mention(bot, here, "ADA", "are you there?")
    assert posted(bot.hub)[-1] == ("Ben", 10, "@ada are you there?")
    assert messages(bot.hub, ada) == ["@ada are you there?"] and messages(bot.hub, kit) == []
    assert bot.hub.runners[ada].wakes == woken + 1  # type: ignore[attr-defined]
    assert not bot.store.is_in(10, ada)
    here.delete_original_response.assert_awaited_once()


async def test_mention_in_a_thread_brings_them_in(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada", place=10)
    here, _ = used(kind=discord.Thread, place=21)
    await mention(bot, here, "ada", "look at these")
    assert bot.store.is_in(21, ada)


async def test_mention_says_why_when_it_posts_nothing(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada")
    await bot.hub.ended(ada, "they chose to", handed_to=None)
    before = len(posted(bot.hub))
    here, _ = used()
    await mention(bot, here, "ada", "hello?")
    assert "no agent here goes by ada" in here.followup.send.await_args.args[0]
    here.delete_original_response.assert_not_awaited()
    for interaction, answer in (used(may_write=False), used(server=2), used(kind=discord.VoiceChannel)):
        await mention(bot, interaction, "ada", "hello?")
        answer.assert_awaited_once()
    with pytest.raises(Refused):
        await bot.hub.mention(BEN, 10, "nobody", "hello?")
    assert len(posted(bot.hub)) == before


# The models `/spawn` lists.

EFFORTS = ["low", "medium", "high", "xhigh", "max"]
BEGUN = {
    "commands": [],
    "models": [
        {"value": "default", "resolvedModel": "claude-opus-5-6", "displayName": "Default (recommended)"},
        {
            "value": "opus",
            "resolvedModel": "claude-opus-5-6",
            "displayName": "Opus 5.6",
            "description": "For complex work and everyday tasks",
            "supportsEffort": True,
            "supportedEffortLevels": EFFORTS,
        },
        {
            "value": "fable",
            "resolvedModel": "claude-fable-5-2",
            "displayName": "Fable",  # as Claude Code names it by some logins, with the version in what's said of it
            "description": "Fable 5.2 · For your toughest challenges",
            "supportsEffort": True,
            "supportedEffortLevels": EFFORTS,
        },
        {"value": "claude-fable-5-2", "resolvedModel": "claude-fable-5-2", "displayName": "Fable 5.2, again"},
        {
            "value": "claude-haiku-4-5-20251001",
            "displayName": "Haiku 4.5",
            "description": "Fastest for quick answers",
            "overflow": True,
        },
        "something Claude Code says one day that isn't a model",
    ],
}
"""What Claude Code says it has as it begins, as it said it once."""

LISTED = [
    {
        "model": "gpt-6.3-astra",
        "displayName": "GPT-6.3 Astra",
        "description": "Frontier agentic coding",
        "hidden": False,
        "supportedReasoningEfforts": [
            {"reasoningEffort": "minimal", "description": "Barely"},
            {"reasoningEffort": "high", "description": "Deeper reasoning"},
            {"reasoningEffort": "persistent", "description": "Until it's done"},
        ],
    },
    {"model": "gpt-6.3-astra-internal", "displayName": "Internal", "hidden": True, "supportedReasoningEfforts": []},
]
"""What Codex says it has, as `model/list` answers."""


async def listed(bot: Bot, interaction: Any, option: str, typed: str) -> list[tuple[str, str]]:
    command: Any = bot.tree.get_command("spawn")
    return [(c.name, c.value) for c in await command._params[option].autocomplete(interaction, typed)]


async def test_spawn_lists_the_models_claude_code_and_codex_said_they_have(bot: Bot) -> None:
    here, _ = used()
    assert await listed(bot, here, "model", "") == [("claude-opus-5-6, hearth's default", "claude-opus-5-6")]
    bot.hub.learn_models("claude", of_claude(BEGUN))
    bot.hub.learn_models("codex", of_codex(LISTED))
    claudes = [
        ("Opus 5.6 (claude-opus-5-6), hearth's default: For complex work and everyday tasks", "claude-opus-5-6"),
        ("Fable 5.2 (claude-fable-5-2): For your toughest challenges", "claude-fable-5-2"),
        ("Haiku 4.5 (claude-haiku-4-5-20251001): Fastest for quick answers", "claude-haiku-4-5-20251001"),
    ]
    assert await listed(bot, here, "model", "") == claudes  # Codex's wait until whoever runs hearth turns it on
    assert await listed(bot, here, "model", " haiku") == claudes[2:]
    assert await listed(bot, here, "model", "Fable 5.2") == claudes[1:2]
    # As Discord asks again once one's chosen, with what's listed of it: still listed, or what's listed is sent instead.
    assert await listed(bot, here, "model", claudes[1][0]) == claudes[1:2]
    assert await listed(bot, here, "model", "default") == claudes[:1]
    object.__setattr__(bot.hub.config, "codex", True)
    astra = ("GPT-6.3 Astra (gpt-6.3-astra), on Codex: Frontier agentic coding", "gpt-6.3-astra")
    assert await listed(bot, here, "model", "") == [*claudes, astra]
    assert await listed(bot, here, "model", "internal") == []
    elsewhere, _ = used(server=2)
    assert await listed(bot, elsewhere, "model", "") == []
    # What they said is kept, for wick to list as it starts again, before any session has.
    assert Store(bot.hub.config.db).models() == bot.hub.known_models()
    bot.hub.learn_models("claude", [])  # Claude Code saying nothing takes nothing away
    assert len(bot.hub.known_models()) == 4


async def test_spawn_lists_how_hard_the_model_chosen_may_think(bot: Bot) -> None:
    bot.hub.learn_models("claude", of_claude(BEGUN))
    bot.hub.learn_models("codex", of_codex(LISTED))
    object.__setattr__(bot.hub.config, "codex", True)
    here, _ = used()

    async def efforts(model: str | None, typed: str = "") -> list[tuple[str, str]]:
        here.namespace = Mock(model=model)
        return await listed(bot, here, "effort", typed)

    assert await efforts(None) == [(e, e) for e in EFFORTS]  # hearth's default model
    assert await efforts("claude-opus-5-6", "XH") == [("xhigh", "xhigh")]
    assert await efforts("claude-haiku-4-5-20251001") == []  # Claude Code says it takes none
    assert await efforts("Haiku 4.5 (claude-haiku-4-5-20251001): Fastest for quick answers") == []  # as it's listed
    # Codex's, but what wick doesn't pass on.
    assert await efforts("gpt-6.3-astra") == [
        ("high: Deeper reasoning", "high"),
        ("persistent: Until it's done", "persistent"),
    ]
    # A model nobody said they have, as typed: each that what runs it takes.
    assert [e for _, e in await efforts("son")] == EFFORTS
    assert "persistent" in [e for _, e in await efforts("gpt-7")]


async def test_what_claude_code_and_codex_say_they_have_is_kept_as_a_session_starts(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Begun:
        """Claude Code, as far as beginning goes."""

        def __init__(self, options: object) -> None: ...

        async def connect(self) -> None: ...

        async def get_server_info(self) -> dict[str, Any]:
            return BEGUN

    class Listing:
        """Codex, as far as being asked what it has goes."""

        async def ask(self, method: str, **params: Any) -> dict[str, Any]:
            assert method == "model/list"
            return {"data": LISTED}

    monkeypatch.setattr("wick.agent.ClaudeSDKClient", Begun)
    monkeypatch.setattr(Runner, "options", lambda self, own=None: None)
    ada = await spawn(hub, name="ada")
    await Runner(hub, ada).open({})
    assert [m.id for m in hub.store.models("claude")] == [
        "claude-opus-5-6",
        "claude-fable-5-2",
        "claude-haiku-4-5-20251001",
    ]
    assert await CodexRunner(hub, ada).effort_for(Listing(), "gpt-6.3-astra", "high") == "high"  # type: ignore[arg-type]
    assert [m.id for m in hub.store.models("codex")] == ["gpt-6.3-astra"]


async def test_what_claude_code_and_codex_said_isnt_kept_of_is_asked_as_wick_starts(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    async def claude(config: object) -> list[Model]:
        asked.append("claude")
        return of_claude(BEGUN)

    async def codex(config: object) -> list[Model]:
        asked.append("codex")
        raise RuntimeError("no login")

    monkeypatch.setattr("wick.hub.claude_models", claude)
    monkeypatch.setattr("wick.hub.codex_models", codex)
    await hub.ask_for_models()
    assert asked == ["claude"]  # Codex once it's on
    assert len(hub.store.models("claude")) == 3
    object.__setattr__(hub.config, "codex", True)
    await hub.ask_for_models()  # Codex not answering is said in the log, and stops nothing
    assert asked == ["claude", "codex"]  # what Claude Code said is kept, so it isn't asked again


async def test_spawn_takes_an_effort_as_typed_and_says_when_the_model_cant(bot: Bot) -> None:
    here, _ = used()
    command: Any = bot.tree.get_command("spawn")
    await command.callback(here, effort="persistent", model="claude-fable-5-2")
    assert "effort is one of low, medium, high, xhigh, max" in here.followup.send.await_args.args[0]
    await command.callback(here, effort="xhigh", model="claude-fable-5-2", name="ada")
    ada = bot.store.agent_named("ada")
    assert ada is not None and (ada.model, ada.effort) == ("claude-fable-5-2", "xhigh")


async def test_spawn_takes_a_model_as_its_listed_or_by_its_name(bot: Bot) -> None:
    """Discord sends what's listed of a model, not its id, when what was chosen is no longer listed as it's sent."""
    bot.hub.learn_models("claude", of_claude(BEGUN))
    command: Any = bot.tree.get_command("spawn")
    for name, model in (
        ("ada", "Fable 5.2 (claude-fable-5-2): For your toughest challenges"),
        ("bea", " fable 5.2"),
        ("cy", "Opus 5.6 (claude-opus-5-6), hearth's default: For complex work and everyday tasks"),
        ("di", "claude-sonnet-9"),  # one nobody said they have, passed on for Claude Code to take or refuse
    ):
        await command.callback(used()[0], model=model, name=name)
    assert [bot.store.agent_named(n).model for n in ("ada", "bea", "cy", "di")] == [  # type: ignore[union-attr]
        "claude-fable-5-2",
        "claude-fable-5-2",
        "claude-opus-5-6",
        "claude-sonnet-9",
    ]


# A thread with nobody started in it.


async def thread(bot: Bot, interaction: Any, topic: str, message: str | None = None, **how: Any) -> str:
    """Use `/thread`, and say what it answers."""
    command: Any = bot.tree.get_command("thread")
    await command.callback(interaction, topic, message, **how)
    return interaction.followup.send.await_args.args[0]


def may_open_threads(interaction: Any, *, private: bool = True, bot_too: bool = True) -> Any:
    """Have whoever uses a command, and the bot, able to open threads where it's used: public ones, and private ones too
    unless not."""
    may = discord.Permissions(create_public_threads=True, create_private_threads=private, send_messages_in_threads=True)
    interaction.permissions = may
    interaction.app_permissions = may if bot_too else discord.Permissions(create_public_threads=True)
    return interaction


def opened_as(bot: Bot, topic: str) -> Place:
    (opened,) = [p for p in bot.store.places() if p.name == topic]
    return opened


async def test_thread_is_private_unless_you_say(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada", place=10)
    kit = await spawn(bot.hub, name="kit", place=20)
    woken = bot.hub.runners[ada].wakes  # type: ignore[attr-defined]
    told = await thread(bot, may_open_threads(used(place=20)[0]), "Beans", "@ada which of these would you plant?")
    opened = opened_as(bot, "Beans")
    assert (opened.kind, opened.within) == ("private thread", 20)
    assert told == f"Opened <#{opened.id}>, private. ada is in it."
    assert (opened.id, BEN.id) in bot.hub.discord.added  # type: ignore[attr-defined]
    assert posted(bot.hub)[-3:] == [
        ("hearth", opened.id, "-# **Ben** opened this thread."),
        ("Ben", opened.id, "@ada which of these would you plant?"),
        ("hearth", opened.id, "-# **Ben** brought **ada** in."),
    ]
    ben = await bot.hub.account_of(Someone("person", BEN.id, BEN.display))
    circle = await bot.hub.hearth.circle(await bot.hub.circle_of(opened.id), ben)
    in_it = {m["id"] for m in circle["members"]}
    assert not circle["open"] and {ben, await bot.hub.account_of(Someone("agent", ada, ""))} <= in_it
    assert await bot.hub.account_of(Someone("agent", kit, "")) not in in_it
    assert messages(bot.hub, ada) == ["@ada which of these would you plant?"]
    assert bot.hub.runners[ada].wakes == woken + 1  # type: ignore[attr-defined]
    assert not [i for i in bot.store.unread(kit) if "Beans" in i.text]  # though kit is in the channel
    assert f"no place {opened.id}" in await call(bot.hub, kit, "read", place=str(opened.id))


async def test_thread_opens_to_whoever_sees_the_channel_if_you_say(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada", place=10)
    kit = await spawn(bot.hub, name="kit", place=20)
    here = may_open_threads(used(place=20)[0])
    told = await thread(bot, here, "Beans", "@ada which of these would you plant?", private=False)
    opened = opened_as(bot, "Beans")
    assert (opened.kind, opened.within) == ("thread", 20)
    assert told == f"Opened <#{opened.id}>, public. ada is in it."
    assert posted(bot.hub)[-3:] == [
        ("hearth", opened.id, "-# **Ben** opened this thread."),
        ("Ben", opened.id, "@ada which of these would you plant?"),
        ("hearth", opened.id, "-# **Ben** brought **ada** in."),
    ]
    assert bot.store.members(opened.id) == [ada]
    notices = [i for i in bot.store.unread(kit) if i.kind == "notice" and "Ben opened a thread" in i.text]
    assert len(notices) == 1 and not notices[0].wakes and messages(bot.hub, kit) == []


async def test_thread_without_a_message_opens_with_nobody_in_it_but_whoever_opened_it(bot: Bot) -> None:
    told = await thread(bot, may_open_threads(used(place=20)[0]), "Beans")
    opened = opened_as(bot, "Beans")
    assert told == f"Opened <#{opened.id}>, private. No agent is in it yet."
    assert bot.store.members(opened.id) == []
    assert posted(bot.hub)[-1] == ("hearth", opened.id, "-# **Ben** opened this thread.")
    ben = await bot.hub.account_of(Someone("person", BEN.id, BEN.display))
    assert (await bot.hub.hearth.circle(await bot.hub.circle_of(opened.id), ben))["in_it"]


async def test_thread_is_only_for_whoever_may_open_one_in_a_channel(bot: Bot) -> None:
    before = len(posted(bot.hub))
    command: Any = bot.tree.get_command("thread")
    may_not, _ = used()  # may write in threads, but not open one
    elsewhere, in_a_thread = (may_open_threads(used(**how)[0]) for how in ({"server": 2}, {"kind": discord.Thread}))
    only_public = may_open_threads(used()[0], private=False)
    bot_only_public = may_open_threads(used()[0], bot_too=False)
    for interaction in (may_not, elsewhere, in_a_thread, only_public, bot_only_public):
        await command.callback(interaction, "Beans")
        interaction.response.send_message.assert_awaited_once()
        interaction.followup.send.assert_not_awaited()
    assert "can't open private threads" in only_public.response.send_message.await_args.args[0]
    assert "needs Create Private Threads" in bot_only_public.response.send_message.await_args.args[0]
    assert len(posted(bot.hub)) == before and not [p for p in bot.store.places() if p.name == "Beans"]
    assert "public" in await thread(bot, only_public, "Beans", private=False)


async def test_an_agents_role_in_a_commands_message_names_them(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    in_server(bot, monkeypatch)
    ada = await spawn(bot.hub, name="ada", place=10)
    await bot.show_roles()
    (role_id,) = bot.store.roles_in(1)
    await bot.hub.rename(ada, "rowan")  # before Discord's role is renamed: it reads as who they are now
    other = 999
    told = await thread(bot, may_open_threads(used(place=20)[0]), "Beans", f"<@&{role_id}> and <@&{other}>, look")
    opened = opened_as(bot, "Beans")
    assert told == f"Opened <#{opened.id}>, private. rowan is in it."
    assert messages(bot.hub, ada) == [f"@rowan and <@&{other}>, look"]


# Who sees what on Discord, and hearth no more than that.


def channel_of(*, everyone: bool = True, seen_by: tuple[int, ...] = (), kind: type = discord.TextChannel) -> Any:
    """A channel the whole server sees, or only some of it."""
    made = Mock(spec=kind, id=70, parent_id=20)
    made.name = "somewhere"
    made.guild = Mock(id=1, default_role="everyone")

    def permissions(who: Any) -> discord.Permissions:
        return discord.Permissions(view_channel=everyone or getattr(who, "id", None) in seen_by)

    made.permissions_for = permissions
    return made


def not_found() -> discord.NotFound:
    return discord.NotFound(Mock(status=404, reason="Not Found"), "Unknown")


def test_a_channel_and_its_threads_are_closed_where_some_dont_see_them() -> None:
    assert not place_of(channel_of()).private and place_of(channel_of(everyone=False)).private
    thread = channel_of(kind=discord.Thread)
    thread.type = discord.ChannelType.public_thread
    for parent, private in ((channel_of(), False), (channel_of(everyone=False), True), (None, True)):
        thread.parent = parent
        assert place_of(thread).private == private


async def test_who_still_sees_a_place_is_asked_of_discord_each_time(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = channel_of(everyone=False, seen_by=(CLEO.id,))
    there = {CLEO.id, BEN.id}

    async def fetch_member(user: int) -> Any:
        if user not in there:
            raise not_found()
        return Mock(id=user)

    channel.guild.fetch_member = fetch_member
    monkeypatch.setattr(bot, "get_guild", lambda _: channel.guild)
    monkeypatch.setattr(bot, "channel", AsyncMock(return_value=channel))
    assert await bot.still_sees(CLEO.id, 70) and not await bot.still_sees(BEN.id, 70)
    there.discard(CLEO.id)
    assert not await bot.still_sees(CLEO.id, 70) and not await bot.still_sees(CLEO.id, None)
    assert await bot.still_sees(BEN.id, None)
    # In a private thread, seeing its channel isn't being in it.
    thread = channel_of(kind=discord.Thread)
    thread.type, thread.guild = discord.ChannelType.private_thread, channel.guild
    thread.fetch_member = AsyncMock(side_effect=not_found())
    monkeypatch.setattr(bot, "channel", AsyncMock(return_value=thread))
    assert not await bot.still_sees(BEN.id, 71)
    thread.fetch_member = AsyncMock()
    assert await bot.still_sees(BEN.id, 71)
    monkeypatch.setattr(bot, "channel", AsyncMock(side_effect=not_found()))
    assert not await bot.still_sees(BEN.id, 72)


async def test_only_whoever_is_in_the_server_reaches_an_agent_by_dm(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    ada = await spawn(bot.hub, name="ada")

    def written(text: str) -> Any:
        user = Mock(id=CLEO.id, display_name="Cleo", display_avatar=Mock(url="https://cdn.example/c.png"))
        user.name = CLEO.handle
        return Mock(id=next(ids), author=user, clean_content=text, reference=None, attachments=[], reply=AsyncMock())

    monkeypatch.setattr(bot, "still_sees", AsyncMock(return_value=False))
    await bot.dm_in(written("@ada let me in"))
    assert messages(bot.hub, ada) == []
    monkeypatch.setattr(bot, "still_sees", AsyncMock(return_value=True))
    unsure = written("hello?")
    await bot.dm_in(unsure)
    assert "Who's it for?" in unsure.reply.await_args.args[0]
    once = written("@ada it's Cleo")
    await bot.dm_in(once)
    await bot.dm_in(once)  # Discord says it again as the bot catches up
    assert messages(bot.hub, ada) == ["@ada it's Cleo"]


async def test_only_whoever_said_something_answers_whether_it_may_be_quoted(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada")
    await bot.hub.enter(22, ada)
    message = await bot.hub.heard(said(22, "I half expected it"))
    circle = await bot.hub.circle_of(10)
    account = await bot.hub.account_of(bot.hub.named("ada")[0])
    await bot.hub.hearth.ask_to_quote(message, circle, account)
    may = lambda: bot.hub.hearth.would_say(circle, f'<quote message="{message}"/>', account)  # noqa: E731
    for who, allowed in ((CLEO, False), (BEN, True)):
        interaction, _ = used()
        interaction.client = bot
        interaction.user.id = who.id
        interaction.response.edit_message = AsyncMock()
        await MayQuote(True, message, circle).callback(interaction)
        assert interaction.response.edit_message.await_count == int(allowed)
        if allowed:
            assert (await may())[0]["words"] == "I half expected it"
        else:
            with pytest.raises(Refused, match="only if they agree"):
                await may()


async def test_bring_brings_a_conversation_for_whom_they_say_and_takes_it_back(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada")
    command: Any = bot.tree.get_command("bring")
    file = Mock(read=AsyncMock(return_value=lines(*SESSION)))
    interaction, answered = used()
    await command.callback(interaction, None, None, "ada")
    assert "its link, or its file" in answered.await_args.args[0]
    interaction, _ = used()
    await command.callback(interaction, None, file, "ada")
    sent = interaction.followup.send.await_args
    assert sent.kwargs["ephemeral"] and "4 messages" in sent.args[0] and "**ada** can read it" in sent.args[0]
    [button] = sent.kwargs["view"].children
    [circle] = [c for c in bot.hub.place.world.circles.values() if c.whose is not None]  # type: ignore[attr-defined]
    kept = bot.store.place_of_circle(circle.id)
    assert (
        button.item.custom_id == f"hearth:take-back:{circle.id}" and kept is not None and bot.store.is_in(kept.id, ada)
    )  # type: ignore[union-attr]
    for who, gone in ((CLEO, False), (BEN, True)):
        pressed, _ = used()
        pressed.client, pressed.user.id, pressed.user.name = bot, who.id, who.handle
        pressed.response.edit_message = AsyncMock()
        await TakeBack(circle.id).callback(pressed)
        assert pressed.followup.send.await_args.args[0].startswith("-# It's taken back") == gone
    interaction, _ = used()
    await command.callback(interaction, "https://example.org/share/x", None, None)
    assert "Not done" in interaction.followup.send.await_args.args[0]


async def test_a_channel_that_opens_is_told_of_to_every_agent_without_waking_them(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada")
    bot.hub.store.mark_read(bot.hub.store.unread(ada))

    def channel(id_: int, name: str, *, everyone: bool = True, category: str | None = None) -> Any:
        made = Mock(spec=discord.TextChannel, id=id_, guild=Mock(id=1), category=None)
        made.name = name
        if category is not None:
            made.category = Mock()
            made.category.name = category
        made.permissions_for.return_value = Mock(view_channel=everyone)
        return made

    await bot.on_guild_channel_create(channel(501, "studio"))
    await bot.on_guild_channel_create(channel(502, "mods", everyone=False))
    await bot.on_guild_channel_create(channel(503, "cairn", category="Circles"))  # one wick opened, for a circle
    await bot.on_guild_channel_update(channel(501, "studio"), channel(501, "the-studio"))
    (told,) = bot.hub.store.unread(ada)
    assert told.kind == "notice" and not told.wakes and "#studio (501)" in told.text and "`join`" in told.text
    assert bot.hub.store.place(501) is not None and bot.hub.store.place(501).name == "the-studio"  # type: ignore[union-attr]
