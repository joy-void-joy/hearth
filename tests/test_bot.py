"""What Discord shows of who's awake, and saying something to one of them: with a made-up Discord, never connected."""

from __future__ import annotations

import itertools
from typing import Any
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from test_conversations import SESSION, lines
from test_hub import BEN, CLEO, hub, ids, messages, posted, said, spawn  # noqa: F401 - `hub` is a fixture

from wick.bot import ASLEEP, AWAKE, Bot, MayQuote, TakeBack, board_of, laid_out, place_of
from wick.hub import STATUS_LIMIT, Hub, status_of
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


async def test_the_status_changes_only_as_who_is_awake_does(bot: Bot) -> None:
    ada = await spawn(bot.hub, name="ada")
    await spawn(bot.hub, name="kit")
    await bot.show_who()
    await bot.show_who()
    wake(bot.hub, ada)
    await bot.show_who()
    shown = [(c.kwargs["activity"].name, c.kwargs["status"]) for c in bot.change_presence.await_args_list]  # type: ignore[attr-defined]
    assert shown == [
        ("asleep: ada, kit", discord.Status.idle),
        ("awake: ada · asleep: kit", discord.Status.online),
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
    many = [(Mock(model="claude-opus-5-6-20261101"), doing) for doing in ("in a turn", "asleep") for _ in range(60)]
    for n, (agent, _) in enumerate(many):
        agent.name, agent.id = f"{n:032}", n
    view = laid_out(board_of(many, dict.fromkeys(range(120), "x" * 500)))
    assert len(words(view)) <= 4000 and words(view).count("and 40 more") == 2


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


async def test_invite_gives_whoever_asks_a_way_in_that_nobody_else_sees(bot: Bot) -> None:
    command: Any = bot.tree.get_command("invite")
    for agent in ("cairn", None):
        interaction, _ = used()
        await command.callback(interaction, agent)
        assert interaction.response.defer.await_args.kwargs["ephemeral"]
        sent = interaction.followup.send.await_args
        assert sent.kwargs["ephemeral"] and "/in/" in sent.args[0] and "on the machine hearth runs on" in sent.args[0]
    assert [p.id for p in bot.store.with_a_way_in()] == [BEN.id]
    interaction, answered = used(server=2)
    await command.callback(interaction, "cairn")
    assert "isn't for this server" in answered.await_args.args[0]
