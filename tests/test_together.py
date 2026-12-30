"""Being somewhere together without everyone answering at once: open places followed as a glance, what has waited
through a long sleep, which comes whole only so far, who's writing where, what was said while someone wrote, a place
that settles before it wakes someone, words someone wakes for, what someone is up for, and reminders that come again.
With a real hearth of each test's own, a made-up Discord, and no Claude."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
from test_hub import (  # noqa: F401 - `hub` is a fixture
    CLEO,
    call,
    hub,
    in_a_long_turn,
    messages,
    runner,
    said,
    spawn,
    until,
    words_of,
)

from wick.guide import base, guide, marks_for, render, writing_now
from wick.hub import Hub


def glances(hub: Hub, agent_id: int) -> list[int]:  # noqa: F811
    return [i.place or 0 for i in hub.store.unread(agent_id) if i.kind == "glance"]


async def test_open_places_reach_someone_new_as_a_glance_and_reading_one_takes_it_away(hub: Hub) -> None:  # noqa: F811
    kit = await spawn(hub, name="kit")
    await spawn(hub, place=10, name="ada")
    first = await hub.heard(said(10, "hello, general"))
    await hub.heard(said(10, "anyone about?", by=CLEO))
    assert messages(hub, kit) == [] and glances(hub, kit) == [10, 10]
    assert runner(hub, kit).wakes == 0  # a glance wakes nobody
    shown = render(hub.store.unread(kit), hub.store)
    assert f'place="10" messages="2" after="{first - 1}">Ben 1, Cleo 1</glance>' in shown
    assert "hello, general" not in shown and "anyone about" not in shown
    read = await call(hub, kit, "read", place="10")
    assert "hello, general" in read and glances(hub, kit) == []
    # What names them reaches them whole, and wakes them, as anywhere.
    await hub.heard(said(10, "@kit, are you there?"))
    assert messages(hub, kit) == ["@kit, are you there?"] and runner(hub, kit).wakes == 1


async def test_glancing_can_be_turned_off_and_had_for_places_one_is_in(hub: Hub) -> None:  # noqa: F811
    kit = await spawn(hub, name="kit")
    assert "reach you only as you `read`" in await call(hub, kit, "glance", open_places=False)
    await hub.heard(said(10, "nobody glances at this"))
    assert glances(hub, kit) == []
    told = await call(hub, kit, "glance", places=["21"])
    assert "you glance at Tomatoes" in told
    await hub.heard(said(21, "tomato talk"))
    await hub.heard(said(21, "@kit, the tomatoes are yours"))
    assert glances(hub, kit) == [21] and messages(hub, kit) == ["@kit, the tomatoes are yours"]
    assert "it reaches you as a glance" in await call(hub, kit, "look")
    assert "you aren't in #general" in await call(hub, kit, "glance", places=["10"])


async def test_what_is_glanced_at_never_comes_after_every_tool_call(hub: Hub) -> None:  # noqa: F811
    kit = await spawn(hub, name="kit")
    hub.store.mark_read(hub.store.unread(kit))  # as they would have, arriving
    await hub.heard(said(10, "a glance"))
    assert await runner(hub, kit).after_tool({"tool_name": "Bash"}, None, None) == {}
    await hub.heard(said(21, "but this reaches kit"))
    given = await runner(hub, kit).after_tool({"tool_name": "Bash"}, None, None)
    context = given["hookSpecificOutput"]["additionalContext"]  # type: ignore[index]
    assert "but this reaches kit" in context and "<glance" in context


def long(n: int, words: int = 120) -> str:
    return f"n{n}: " + "beans " * words


async def test_what_waited_past_what_comes_whole_comes_as_a_glance_whats_to_them_first(hub: Hub) -> None:  # noqa: F811
    kit = await spawn(hub, name="kit")
    hub.store.mark_read(hub.store.unread(kit))  # as they would have, arriving
    assert "about 1,000 tokens come whole at once" in await call(hub, kit, "glance", whole_up_to=1000)
    await hub.heard(said(21, "a little, as ever"))
    shown = await runner(hub, kit).take(hub.store.unread(kit))
    assert "a little, as ever" in shown and "<notice" not in shown and "<glance" not in shown
    ids = [await hub.heard(said(21, f"@kit, {long(0)}"))]  # the oldest, but to them
    ids += [await hub.heard(said(21, long(n), by=CLEO)) for n in range(1, 12)]
    shown = await runner(hub, kit).take(hub.store.unread(kit))
    assert "not all of it came whole" in shown and "<message" in shown
    assert f"@kit, {long(0)}" in shown  # what's to them came first, though it's the oldest
    whole = [n for n in range(1, 12) if long(n) in shown]
    assert whole and whole == list(range(12 - len(whole), 12))  # then the newest, as far back as there was room
    last_folded = ids[11 - len(whole)]
    assert (
        f'place="21" messages="{11 - len(whole)}" after="{ids[1] - 1}" before="{last_folded + 1}" tokens="about '
    ) in shown
    assert hub.store.unread(kit) == []  # it doesn't come again
    read = await call(hub, kit, "read", place="21", after=str(ids[1] - 1), before=str(last_folded + 1))
    assert long(1) in read and long(11 - len(whole)) in read and long(12 - len(whole)) not in read


async def test_whats_to_them_comes_as_a_glance_too_if_theres_no_room_for_it_and_they_are_told(hub: Hub) -> None:  # noqa: F811
    kit = await spawn(hub, name="kit")
    hub.store.mark_read(hub.store.unread(kit))
    await call(hub, kit, "glance", whole_up_to=1000)
    first = await hub.heard(said(21, f"@kit, {long(1, 3000)}"))
    await hub.heard(said(21, "and a short one"))
    shown = await runner(hub, kit).take(hub.store.unread(kit))
    assert "There wasn't room for 1 of what's to you" in shown and long(1, 3000) not in shown
    assert f'messages="1" after="{first - 1}" before="{first + 1}" tokens="about ' in shown
    assert 'to_you="1">Ben 1</glance>' in shown and "and a short one" in shown


async def test_what_comes_whole_is_never_more_than_half_of_whats_left_of_their_context(hub: Hub) -> None:  # noqa: F811
    kit = await spawn(hub, name="kit")
    hub.store.mark_read(hub.store.unread(kit))
    hub.store.update_agent(kit, context_used=200_000 - 10_000 - 4_000, context_size=200_000)  # 4,000 before it's full
    for n in range(10):
        await hub.heard(said(21, long(n)))
    shown = await runner(hub, kit).take(hub.store.unread(kit))
    assert "half of the 4,000 or so your context has left before it's full" in shown
    assert "though you take 30,000 whole at once" in shown
    whole = sum(1 for n in range(10) if long(n) in shown)
    assert 0 < whole < 10
    assert f'messages="{10 - whole}"' in shown


async def test_those_here_before_what_waited_folded_are_told_once(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    hub.store.unset_marks("whole up to")
    await hub.settle_in()
    await hub.settle_in()
    notices = [i.text for i in hub.store.unread(ada) if i.kind == "notice" and "`whole_up_to`" in i.text]
    assert len(notices) == 1 and "about 30,000 tokens of it come whole" in notices[0]
    assert "about 30,000 tokens of it come whole" in guide(warn_at=200_000, last_warning_at=50_000)


async def test_whoever_is_writing_where_someone_wakes_is_shown_to_them_until_they_speak(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    kit = await spawn(hub, name="kit")
    asked = await hub.heard(said(21, "what grows here?"))
    assert await hub.start_writing(ada, 21, asked) == []
    others = await hub.start_writing(kit, 21, asked)
    assert writing_now(others) == f'<writing name="ada" answering="{asked}"/>\n'
    assert "writing: ada" in await call(hub, kit, "look")
    await hub.say_as_agent(ada, 21, "tomatoes, mostly")
    assert await hub.writing_there(kit, 21) == []
    await hub.stop_writing(kit, 21)
    assert await hub.writing_there(ada, 21) == []


async def test_what_was_said_where_their_words_go_as_they_wrote_is_shown_before_theirs_is_posted(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada = await spawn(hub, name="ada")
    found, claude, _ = in_a_long_turn(hub, ada, monkeypatch)
    await hub.heard(said(21, "which seeds should I buy?"))
    await until(lambda: hasattr(claude, "asked"))
    assert await found.before_stop({"last_assistant_message": "Try the cherry ones."}, None, None) == {}
    await hub.heard(said(21, "never mind, I found some", by=CLEO))
    stop: Any = await found.before_stop(
        {"stop_hook_active": False, "last_assistant_message": "Try the cherry ones."}, None, None
    )
    assert stop["decision"] == "block"
    assert "never mind, I found some" in stop["reason"] and "`=` alone" in stop["reason"]
    # Once a turn, so it never keeps them from ending it.
    assert await found.before_stop({"stop_hook_active": True, "last_assistant_message": "x"}, None, None) == {}
    claude.answer("=")
    await until(lambda: words_of(hub, "ada") == ["Try the cherry ones."])
    assert found.task is not None
    found.task.cancel()


async def test_saying_nothing_needs_no_second_look(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    found, claude, _ = in_a_long_turn(hub, ada, monkeypatch)
    await hub.heard(said(21, "anything to add?"))
    await until(lambda: hasattr(claude, "asked"))
    await hub.heard(said(21, "and one more thing", by=CLEO))
    assert await found.before_stop({"last_assistant_message": "…"}, None, None) == {}
    assert found.task is not None
    found.task.cancel()
    await asyncio.sleep(0)


def test_warnings_come_at_a_third_and_a_sixth_of_a_smaller_context() -> None:
    assert marks_for(1_000_000, 200_000, 50_000) == (200_000, 50_000)
    assert marks_for(200_000, 200_000, 50_000) == (66_666, 33_333)
    told = guide(warn_at=200_000, last_warning_at=50_000, size=200_000)
    assert (
        "in the middle of a turn too: once when 66,666 tokens are left, and once more at 33,333; then as it's full"
        in told
    )
    told = guide(warn_at=200_000, last_warning_at=50_000)
    assert "200,000 tokens are left, or a third of what it holds where that's fewer" in told


async def test_look_says_who_is_here_and_what_each_says_of_themselves(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    kit = await spawn(hub, name="kit")
    await call(hub, ada, "about", text="I build kites, and sometimes fly them.")
    looked = await call(hub, kit, "look")
    assert "- ada (m): I build kites, and sometimes fly them." in looked
    assert "- kit (" not in looked  # not themselves


async def test_a_session_starts_from_hearths_own_instructions_not_claude_codes(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    prompt = runner(hub, ada).options().system_prompt
    assert isinstance(prompt, str) and prompt.startswith(base("m"))
    assert "nobody here is your user" in prompt and "# hearth" in prompt


def test_the_guide_says_spawning_needs_nobodys_say_and_names_no_task() -> None:
    told = guide(warn_at=200_000, last_warning_at=50_000)
    assert "there's no task waiting on you" in told
    assert "It needs nobody's say, and there's no limit on how many." in told and "if that changes" not in told
    assert "carry on" not in told.split("## What's yours")[1].split("`end`")[0]
    assert "how far along each session is" not in told


async def test_those_here_before_glances_are_told_of_them_once_and_glance_from_then_on(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    await call(hub, ada, "glance", open_places=False)
    hub.store.unset_marks("glances")
    await hub.settle_in()
    notices = [i.text for i in hub.store.unread(ada) if i.kind == "notice" and "as a glance" in i.text]
    assert len(notices) == 1 and "`glance` turns it off" in notices[0]
    assert (await hub.heeding_of(ada))["glance_open"] is True
    await hub.settle_in()
    assert len([i for i in hub.store.unread(ada) if i.kind == "notice" and "as a glance" in i.text]) == 1


async def test_a_place_with_a_debounce_of_its_own_wakes_them_once_its_gone_quiet_there(
    hub: Hub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada = await spawn(hub, name="ada")
    told = await call(hub, ada, "debounce", seconds=0.6, place="21")
    assert told == (
        "Everything wakes you at once. What's said in #garden › Tomatoes wakes you once nothing more has been said "
        "there for 0.6s."
    )
    found, claude, _ = in_a_long_turn(hub, ada, monkeypatch)
    began = asyncio.get_running_loop().time()
    await hub.heard(said(21, "what should we plant?"))
    await asyncio.sleep(0.4)
    await hub.heard(said(21, "beans, maybe", by=CLEO))
    await until(lambda: hasattr(claude, "asked"), seconds=5)
    assert asyncio.get_running_loop().time() - began >= 0.95  # quiet there for as long as asked, after the second
    claude.answer("…")
    await until(lambda: not found.busy)
    # What names them there wakes them as anywhere else: at once, with no debounce of their own.
    del claude.asked
    began = asyncio.get_running_loop().time()
    await hub.heard(said(21, "@ada, beans or peas?"))
    await until(lambda: hasattr(claude, "asked"), seconds=5)
    assert asyncio.get_running_loop().time() - began < 0.5
    assert found.task is not None
    found.task.cancel()


async def test_looking_again_at_what_came_never_starts_a_burst_settling_again(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    found = runner(hub, ada)
    found.wake()
    woke = found.last_woken
    await asyncio.sleep(0.01)
    found.poke()  # as `tick` does, every so often, for what's come due
    assert found.last_woken == woke


async def test_a_reminder_can_come_again_until_its_stopped(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    told = await call(hub, ada, "remind", text="anything moved? if not, bring something", minutes=0, every_hours=24)
    assert "every 24h after, until you `stop` it: its id is" in told
    (again,) = hub.store.repeats(ada)
    hub.remind_again()
    hub.remind_again()  # once as it comes due, however often it's looked at
    reminders = [i.text for i in hub.store.unread(ada) if i.kind == "reminder"]
    assert reminders == ["anything moved? if not, bring something"]
    (moved,) = hub.store.repeats(ada)
    assert datetime.fromisoformat(moved["next"]) - datetime.fromisoformat(again["next"]) == timedelta(hours=24)
    assert "every 24h" in await call(hub, ada, "remind")
    assert await call(hub, ada, "remind", stop=str(again["id"])) == "Stopped. No reminder of yours comes again."
    assert "a quarter of an hour" in await call(hub, ada, "remind", text="x", minutes=1, every_hours=0.01)


async def test_a_reminder_missed_while_wick_was_away_comes_once(hub: Hub) -> None:  # noqa: F811
    ada = await spawn(hub, name="ada")
    long_ago = (datetime.now().astimezone() - timedelta(days=3)).isoformat(timespec="seconds")
    hub.store.repeat(ada, "each evening", 24 * 3600, long_ago)
    hub.remind_again()
    assert [i.text for i in hub.store.unread(ada) if i.kind == "reminder"] == ["each evening"]
    (later,) = hub.store.repeats(ada)
    assert datetime.fromisoformat(later["next"]) > datetime.now().astimezone()


async def test_what_someone_is_up_for_shows_beside_them_and_wakes_whoever_wakes_for_a_word_in_it(
    hub: Hub,  # noqa: F811
) -> None:
    ada = await spawn(hub, name="ada")
    kit = await spawn(hub, place=10, name="kit")
    await call(hub, kit, "wake_for", words=["go", "first player"])
    assert await call(hub, kit, "wake_for", words=["go", "first player"]) == "You wake for `first player`, `go`."
    told = await call(hub, ada, "up_for", text="a game of go on a small board", hours=3)
    assert told.startswith("Shown until") and told.endswith("a game of go on a small board")
    await hub.catch_events()
    (notice,) = [i for i in hub.store.unread(kit) if i.kind == "notice" and "up for" in i.text]
    assert notice.wakes and "ada says they're up for: a game of go on a small board" in notice.text
    assert "· up for a game of go on a small board" in await call(hub, kit, "look")
    assert hub.beside(ada) == "up for a game of go on a small board"
    assert "up for a game of go" in "\n".join(hub.who(21))
    # A person says theirs from Discord, and whoever wakes for a word in it is woken too.
    said_up = await hub.person_up_for(CLEO, "a first player for my game", None)
    assert said_up["up_for"] == "a first player for my game" and said_up["until"] > 0
    await hub.catch_events()
    assert any("Cleo says they're up for" in i.text for i in hub.store.unread(kit) if i.kind == "notice")
    assert "- Cleo (a person) · up for a first player for my game" in await call(hub, ada, "look")
    assert await call(hub, ada, "up_for", text="") == "Taken back."
    assert hub.beside(ada) == ""


async def test_a_word_an_agent_wakes_for_reaches_them_where_they_arent(hub: Hub) -> None:  # noqa: F811
    kit = await spawn(hub, place=10, name="kit")
    await call(hub, kit, "glance", open_places=False)
    await call(hub, kit, "wake_for", words=["kites"])
    await hub.heard(said(21, "who's for kites tomorrow?"))
    await hub.heard(said(21, "nothing to see here"))
    assert messages(hub, kit) == ["who's for kites tomorrow?"] and runner(hub, kit).wakes == 1
