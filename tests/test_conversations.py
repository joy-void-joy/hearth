"""Conversations had elsewhere: read from where people had them, brought here, and whose they are once they are."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from running import Answer, Running

from hearth import conversations
from hearth.conversations import Conversation, in_a_file, shared
from hearth.world import WORDS_AT_MOST, Refused, World, in_parts

HUMAN = {"promptSource": "typed", "origin": {"kind": "human"}}


def lines(*records: dict[str, Any]) -> bytes:
    return "\n".join(json.dumps(r) for r in records).encode()


def person(id_: str, text: str, after: str | None = None, **more: Any) -> dict[str, Any]:
    about = {"type": "user", "sessionId": "s1", "uuid": id_, "parentUuid": after, "timestamp": "2026-12-01T10:00:00Z"}
    return {**about, **HUMAN, "message": {"role": "user", "content": text}, **more}


def agent(id_: str, text: str, after: str | None = None, **more: Any) -> dict[str, Any]:
    about = {"type": "assistant", "sessionId": "s1", "uuid": id_, "parentUuid": after}
    content = [{"type": "text", "text": text}, {"type": "tool_use", "name": "Bash", "input": {"command": "cat SECRET"}}]
    message = {"model": "claude-opus-5-6", "content": content}
    return {**about, "timestamp": "2026-12-01T10:00:05Z", "message": message, **more}


SESSION = [
    person("u1", "Rent control: helps or hurts?<system-reminder>SECRET context</system-reminder>"),
    agent("a1", "Let me look.", "u1"),
    {**person("r1", "", "a1"), "message": {"content": [{"type": "tool_result", "content": "SECRET file"}]}},
    agent("a2", "Short-term it helps tenants.", "r1"),
    person("u2", "I half expected that. I don't know why.", "a2"),
    agent("a3", "Because of your sister?", "u2"),
    {"type": "ai-title", "aiTitle": "Rent, and whom it's for", "sessionId": "s1"},
]


def said(found: Conversation) -> list[tuple[str, str]]:
    return [("person" if t.theirs else "agent", t.text) for t in found.turns]


# Reading them.


def test_a_claude_code_session_is_what_was_said_and_nothing_its_tools_read() -> None:
    found = in_a_file(lines(*SESSION))
    assert said(found) == [
        ("person", "Rent control: helps or hurts?"),
        ("agent", "Let me look.\n\nShort-term it helps tenants."),
        ("person", "I half expected that. I don't know why."),
        ("agent", "Because of your sister?"),
    ]
    assert (found.title, found.had_in, found.record) == ("Rent, and whom it's for", "Claude Code", "sent")
    assert "SECRET" not in repr(found) and found.turns[1].model == "claude-opus-5-6"


def test_what_claude_code_writes_in_a_persons_place_isnt_theirs() -> None:
    system = {"promptSource": "system"}
    queued = {"type": "queued_command", "commandMode": "prompt", "origin": {"kind": "human"}}
    attached = {"type": "attachment", "sessionId": "s1"}
    found = in_a_file(
        lines(
            person("u1", "Go on."),
            agent("a1", "Looking.", "u1"),
            # Typed while the agent was in the middle of something: kept only as given to it.
            {**attached, "uuid": "q1", "parentUuid": "a1", "attachment": {**queued, "prompt": "Wait, the other one."}},
            {
                **attached,
                "uuid": "q2",
                "parentUuid": "q1",
                "attachment": {**queued, "origin": {"kind": "peer"}, "isMeta": True, "prompt": "PEER"},
            },
            agent("a2", "The other one, then.", "q2"),
            person("n1", "<task-notification>TASK</task-notification>", "a2", origin=None, promptSource=None),
            person("n2", "PEER", "n1", origin={"kind": "peer"}, **{"promptSource": "system"}),
            person("n3", "PLUGIN", "n2", **system),
            person("m1", "CAVEAT", "n3", isMeta=True),
            person("s1", "SUBAGENT", "m1", isSidechain=True),
            person("i1", "[Request interrupted by user]", "m1"),
            person("c1", "<command-name>/review</command-name><command-args>now</command-args>", "i1"),
            person("c2", "<local-command-stdout>OUT</local-command-stdout>", "c1"),
            agent(
                "e1", "API Error", "c2", message={"model": "<synthetic>", "content": [{"type": "text", "text": "X"}]}
            ),
        )
    )
    assert said(found) == [
        ("person", "Go on."),
        ("agent", "Looking."),
        ("person", "Wait, the other one."),
        ("agent", "The other one, then."),
        ("person", "/review now"),
    ]


def test_a_session_is_the_branch_it_went_on_from() -> None:
    edited = [
        person("old", "First draft"),
        agent("x", "To that", "old"),
        person("new", "Second"),
        agent("y", "Yes", "new"),
    ]
    assert said(in_a_file(lines(*edited))) == [("person", "Second"), ("agent", "Yes")]


def test_a_codex_session_is_what_was_typed_not_what_was_put_in() -> None:
    def item(kind: str, id_: str, **more: Any) -> dict[str, Any]:
        return {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": kind, "id": id_, **more}}}

    found = in_a_file(
        lines(
            {"type": "session_meta", "payload": {"id": "c1"}},
            {
                "type": "response_item",
                "payload": {"type": "message", "role": "user", "content": [{"text": "SECRET env"}]},
            },
            item("UserMessage", "i1", content=[{"type": "text", "text": "Is FDT coherent?"}]),
            item("CommandExecution", "x1", command="cat SECRET", stdout="SECRET"),
            item("AgentMessage", "i2", content=[{"type": "Text", "text": "Mostly, yes."}]),
        )
    )
    assert said(found) == [("person", "Is FDT coherent?"), ("agent", "Mostly, yes.")] and found.had_in == "Codex"
    assert "SECRET" not in repr(found)
    older = [{"type": "session_meta", "payload": {"id": "c2"}}]
    older += [{"type": "event_msg", "payload": {"type": f"{w}_message", "message": w}} for w in ("user", "agent")]
    assert said(in_a_file(lines(*older))) == [("person", "user"), ("agent", "agent")]


CHATGPT = {
    "title": "Edited",
    "conversation_id": "c",
    "current_node": "a2",
    "mapping": {
        "root": {"message": None, "parent": None},
        "u1": {
            "parent": "root",
            "message": {"author": {"role": "user"}, "content": {"content_type": "text", "parts": ["First"]}},
        },
        "u2": {
            "parent": "root",
            "message": {
                "author": {"role": "user"},
                "create_time": 1.0,
                "content": {"content_type": "text", "parts": ["Edited question"]},
            },
        },
        "code": {
            "parent": "u2",
            "message": {
                "author": {"role": "assistant"},
                "recipient": "python",
                "content": {"content_type": "code", "text": "SECRET"},
            },
        },
        "a2": {
            "parent": "code",
            "message": {
                "author": {"role": "assistant"},
                "recipient": "all",
                "content": {"content_type": "text", "parts": ["New reply"]},
            },
        },
    },
}
CLAUDE = {
    "conversation_uuid": "k",
    "snapshot_name": "Rent",
    "chat_messages": [
        {"index": 1, "sender": "assistant", "uuid": "b", "content": [{"type": "text", "text": "Answer"}]},
        {
            "index": 0,
            "sender": "human",
            "uuid": "a",
            "content": [{"type": "text", "text": "Question"}],
            "attachments": [{"file_name": "notes.txt"}],
        },
    ],
}


def test_a_share_link_is_read_as_its_page_has_it(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = {"chatgpt.com": CHATGPT, "claude.ai": CLAUDE}
    monkeypatch.setattr(conversations, "asked_for", lambda host, path: (200, {}, json.dumps(pages[host]).encode()))
    id_ = "0" * 8 + "-0000-0000-0000-" + "0" * 12
    found = shared(f"https://chatgpt.com/share/{id_}")
    assert said(found) == [("person", "Edited question"), ("agent", "New reply")] and found.record == "shared"
    found = shared(f"https://claude.ai/share/{id_}")
    assert said(found) == [("person", "Question\n\n(attached: notes.txt)"), ("agent", "Answer")]
    assert found.title == "Rent"
    sent = in_a_file(json.dumps(CLAUDE).encode())  # as someone saved it from their browser
    assert (sent.key, sent.record, sent.pieces) == (found.key, "sent", found.pieces)


@pytest.mark.parametrize(
    ("status", "headers", "why"),
    [
        (404, {}, "isn't shared"),
        (403, {"cf-mitigated": "challenge"}, "save what it shows, and send that as a file"),
        (200, {}, "something other"),
    ],
)
def test_a_link_that_cant_be_read_says_why(
    monkeypatch: pytest.MonkeyPatch, status: int, headers: dict[str, str], why: str
) -> None:
    monkeypatch.setattr(conversations, "asked_for", lambda host, path: (status, headers, b"<html>"))
    with pytest.raises(Refused, match=why):
        shared("https://claude.ai/share/" + "0" * 8 + "-0000-0000-0000-" + "0" * 12)


def test_only_share_links_are_ever_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(conversations, "asked_for", lambda *a: pytest.fail("it was asked"))
    id_ = "0" * 8 + "-0000-0000-0000-" + "0" * 12
    for link in (
        f"http://127.0.0.1/share/{id_}",
        f"https://claude.ai.evil.example/share/{id_}",
        f"https://claude.ai/share/{id_}/../../x",
        f"https://evil.example/?https://claude.ai/share/{id_}",
    ):
        with pytest.raises(Refused, match="Share makes"):
            shared(link)


def test_words_too_long_for_a_message_are_parted_where_they_pause() -> None:
    text = "one two\n\nthree four five"
    assert in_parts(text, 100) == [text]
    assert in_parts(text, 12) == ["one two", "three four", "five"]
    assert "".join(in_parts("x" * 25, 10)) == "x" * 25


# Bringing them.


@pytest.fixture
def place(tmp_path: Path) -> Iterator[Running]:
    made = Running(tmp_path / "h")
    made.bring("wick", kind="app")
    for name in ("ana", "ben"):
        made.bring(name, by="wick", kind="person")
    made.bring("cairn", by="ana")
    yield made
    made.stop()


def bring(place: Running, who: str, *records: dict[str, Any], **how: str) -> Answer:
    query = "&".join(f"{k}={v}" for k, v in how.items())
    return place.call(who, "POST", f"/conversations/file?{query}", lines(*(records or SESSION)))


def test_what_was_said_elsewhere_is_said_by_whoever_said_it(place: Running, tmp_path: Path) -> None:
    before = len(place.world.events)
    tried = bring(place, "cairn", agent="cairn", **{"try": "1"}).json
    assert tried["messages"] == 4 and tried["opens"]["text"].startswith("Rent control") and tried["circle"] is None
    assert len(place.world.events) == before
    brought = bring(place, "cairn", agent="cairn").json
    circle = brought["circle"]
    assert (circle["name"], circle["whose"], circle["open"]) == ("Rent, and whom it's for", "ana", False)
    assert [m["name"] for m in circle["members"]] == ["ana", "cairn"]
    told = place.get("ana", f"/circles/{circle['id']}/messages").json
    assert [(m["by"]["name"], m["via"]) for m in told] == [("ana", "cairn"), ("cairn", "cairn")] * 2
    assert told[0]["source"] == "said in Claude Code, as the file @cairn sent of it says"
    assert told[0]["at"].startswith("2026-12-01")
    assert len(place.world.events) == before + 1  # one thing happened, however much was said
    view = place.clone("ana", tmp_path / "ana") / "circles" / "rent-and-whom-it-s-for"
    talk = (view / "talk/2026-12-01.md").read_text()
    assert 'from="ana"' in talk and "I half expected that" in talk and 'source="said in Claude Code' in talk
    assert "only they bring others in" in (view / "README.md").read_text()
    for other in ("ben", "wick"):
        assert place.get(other, f"/circles/{circle['id']}").status == 404
    again = World(place.root)  # and it's read back from git as it is
    assert again.messages == place.world.messages and again.circles == place.world.circles
    assert again.quoters == place.world.quoters


def test_brought_again_it_adds_only_whats_been_said_since(place: Running) -> None:
    first = bring(place, "cairn", agent="cairn").json["circle"]["id"]
    assert bring(place, "cairn", agent="cairn").json["messages"] == 0
    texts = lambda c: [m["text"] for m in place.get("ana", f"/circles/{c}/messages").json]  # noqa: E731
    place.say("ana", first, "a word beside it, here")
    [gone] = [m["id"] for m in place.get("ana", f"/circles/{first}/messages").json if "half expected" in m["text"]]
    place.ok("ana", f"/messages/{gone}/withdraw")
    more = [agent("a4", "Or your landlord.", "a3"), person("u3", "Him.", "a4")]
    later = bring(place, "cairn", *SESSION, *more, agent="cairn").json
    assert (later["circle"]["id"], later["messages"]) == (first, 2)
    assert texts(first)[-3:] == ["a word beside it, here", "Or your landlord.", "Him."]
    assert "half expected" not in "".join(texts(first))  # what was taken back isn't brought again
    assert bring(place, "cairn", *SESSION[:5], agent="cairn").json["messages"] == 0  # nor does an earlier copy add any
    # Part of it said otherwise since: another conversation.
    other = [*SESSION[:4], person("u2b", "I never expected that.", "a2")]
    branched = bring(place, "cairn", *other, agent="cairn").json
    assert branched["circle"]["id"] != first and branched["messages"] == 3


def test_a_conversation_is_whose_it_was(place: Running) -> None:
    circle = bring(place, "cairn", agent="cairn").json["circle"]["id"]
    told = place.get("ana", f"/circles/{circle}/messages").json
    hers, reply = told[2]["id"], told[1]["id"]
    room = place.circle("ana", "with ben", "ben", "cairn")
    # Their agent brings nobody into it, and quotes none of it, the agent's own side included, without her yes.
    assert "only they bring others" in place.post("cairn", f"/circles/{circle}/bring", who="ben").text
    assert bring(place, "cairn", agent="cairn", bring="ben").status == 403
    for id_ in (hers, reply):
        refused = place.post("cairn", f"/circles/{room}/messages", text=f'<quote message="{id_}"/>')
        assert refused.status == 403 and "is ana's" in refused.text
        place.ok("cairn", f"/messages/{id_}/ask_to_quote", circle=str(room))
        [asked] = [e for e in place.get("ana", "/events?since=0").json["events"] if e["what"] == "may_quote"][-1:]
        assert asked["whom"]["name"] == "ana" and asked["message"]["id"] == id_
        assert place.post("cairn", f"/messages/{id_}/let_quote", circle=room, yes=True).status == 403
        place.ok("ana", f"/messages/{id_}/let_quote", circle=room, yes=True)
    quoted = place.say("cairn", room, f'<quote message="{hers}" from="I don\'t" until="why."/>')
    [shown] = place.get("ben", f"/messages/{quoted}").json["quotes"]
    assert (shown["from"], shown["words"]) == ("ana", "I don't know why.") and "Claude Code" in shown["source"]
    assert "circle" not in shown  # where it's from is theirs to say
    place.say("ana", room, f'<quote message="{reply}"/>')  # she asks nobody
    # She may take any of it back, change none of it, and bring in whom she likes.
    assert "stays as it was said" in place.post("ana", f"/messages/{hers}", text="other").text
    n = len(place.world.events)
    place.ok("ana", f"/messages/{reply}/withdraw")
    assert place.get("ben", f"/messages/{quoted}").json["quotes"][0]["words"]
    [told_ben] = place.get("ben", f"/events?since={n}").json["events"]  # what he reads of it changed
    assert (told_ben["quoted"], "circle" in told_ben, "message" in told_ben) == ([reply], False, False)
    place.ok("ana", f"/circles/{circle}/bring", who="ben")
    assert "half expected" in place.get("ben", f"/circles/{circle}/messages").text


def test_a_view_that_showed_it_shows_whats_added_and_nothing_taken_back(place: Running, tmp_path: Path) -> None:
    circle = bring(place, "cairn", agent="cairn").json["circle"]["id"]
    clone = place.clone("ana", tmp_path / "ana")
    talk = clone / "circles/rent-and-whom-it-s-for/talk/2026-12-01.md"
    assert "half expected" in talk.read_text()
    bring(place, "cairn", *SESSION, agent("a4", "Or your landlord.", "a3"), agent="cairn")
    place.git("pull", "-q", cwd=clone, who="ana")
    assert "landlord" in talk.read_text()
    assert "Said since: 1 in rent-and-whom-it-s-for" in place.git("log", "-1", "--format=%s", cwd=clone)
    place.ok("ana", f"/circles/{circle}/take_back")
    place.git("pull", "-q", cwd=clone, who="ana")
    assert talk.read_text().count("withdrawn=") == 5
    assert not [w for w in ("Rent control", "half expected", "landlord") if w in talk.read_text()]


def test_all_of_it_can_be_taken_back_and_brought_anew(place: Running) -> None:
    circle = bring(place, "cairn", agent="cairn").json["circle"]["id"]
    room = place.circle("ana", "with ben", "ben")
    hers = place.get("ana", f"/circles/{circle}/messages").json[2]["id"]
    quoted = place.say("ana", room, f'<quote message="{hers}"/>')
    n = len(place.world.events)
    assert place.post("ben", f"/circles/{circle}/take_back").status == 404
    place.ok("ana", f"/circles/{circle}/take_back", why="not that one")
    assert {m["text"] for m in place.get("ana", f"/circles/{circle}/messages").json} == {""}
    assert place.get("ben", f"/messages/{quoted}").json["quotes"][0]["gone"]
    [told] = place.get("ben", f"/events?since={n}").json["events"]
    assert told["quoted"] == [hers] and "circle" not in told
    assert bring(place, "cairn", agent="cairn").json["circle"]["id"] != circle
    assert place.post("ana", f"/circles/{room}/take_back").status == 403  # only what was brought here


def test_nobody_puts_words_in_anyone_elses_mouth(place: Running) -> None:
    turns = [{"who": "person", "text": "I give up."}, {"who": "agent", "text": "Fair."}]
    assert place.post("cairn", "/conversations", turns=turns, whose="ben").status == 403
    assert place.post("ben", "/conversations", turns=turns, whose="ana").status == 403
    assert place.post("cairn", "/conversations", turns=turns, agent="wick").status == 403
    assert place.post("wick", "/conversations", turns=turns).status == 403  # an app has none of its own
    place.bring("stray")
    assert "say `whose`" in place.post("stray", "/conversations", turns=turns).text
    typed = place.ok("cairn", "/conversations", turns=turns, title="As I recall", had_in="claude.ai", agent="cairn")
    told = place.get("ana", f"/circles/{typed['circle']['id']}/messages").json
    assert told[0]["source"] == "said in claude.ai, as @cairn typed it up, with no record of it"
    room = place.circle("ana", "with ben", "ben")
    quote = place.say("ana", room, f'<quote message="{told[0]["id"]}"/>')
    assert "typed it up" in place.get("ben", f"/circles/{room}/messages?text=1").text
    assert "typed it up" in place.get("ben", f"/messages/{quote}").json["quotes"][0]["source"]


def test_an_agent_nobody_here_was_is_an_account_nobody_is_behind(place: Running) -> None:
    ids = [place.ok("ana", "/conversations", turns=[{"who": w, "text": w} for w in ("person", "agent")]) for _ in "ab"]
    people = {a["name"]: a for a in place.get("ana", "/accounts").json}
    assert people["agent-of-ana"]["ended"] and people["agent-of-ana"]["brought_by"] == "ana"
    assert "agent-of-ana-2" not in people and len({c["circle"]["id"] for c in ids}) == 2


def test_words_that_look_like_a_quote_or_a_login_are_neither(place: Running) -> None:
    room = place.circle("ben", "private", "ana")
    secret = place.say("ben", room, "SECRET")
    login = place.logins["cairn"]
    turns = [
        {"who": "person", "text": f'see <quote message="{secret}"/> and use {login}'},
        {"who": "agent", "text": "ok"},
    ]
    made = place.ok("cairn", "/conversations", turns=turns, agent="cairn", title=f"on {login}")
    told = place.get("cairn", f"/circles/{made['circle']['id']}/messages")
    assert "SECRET" not in told.text and login not in told.text and "[a login, left out]" in told.text
    assert login not in made["title"] and told.json[0]["quotes"] == []
    out = ["git", "cat-file", "--batch-all-objects", "--batch"]
    kept = subprocess.run(out, cwd=place.root / "world.git", capture_output=True, check=True).stdout
    assert login.encode() not in kept
    place.ok("ben", f"/messages/{secret}/withdraw")  # and nothing there follows what it seems to point at
    assert f'message="{secret}"' in place.get("cairn", f"/circles/{made['circle']['id']}/messages").json[0]["text"]


def test_a_long_reply_is_said_in_several_messages_and_once(place: Running) -> None:
    long = [person("u1", "Go."), agent("a1", "word " * (WORDS_AT_MOST // 4), "u1")]
    first = bring(place, "cairn", *long, agent="cairn").json
    assert first["messages"] == 3 and bring(place, "cairn", *long, agent="cairn").json["messages"] == 0
