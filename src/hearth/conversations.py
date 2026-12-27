"""Conversations people had somewhere else, read from what each place keeps of them, to be brought here.

Two things are kept of one: what the person said, and what the agent said. What
an agent's tools read or wrote is left out, since that's files, and sometimes
secrets, and nobody said it. So is what a client writes in the person's place:
a background task's end, another session's message, a plugin's.

Each is read as *pieces*, one for each record the place itself keeps, by its id
there. An agent's pieces in a row are one reply, as whoever read it saw it, so
they're one `Turn` here (`merged`), which remembers what it's made of. Brought
again later, a conversation then adds just what's been said since.

What each place's files and pages look like is as they were in December 2026.
None of it is written down anywhere, so any of it may change. (Most of this is
mcp_comm's.)
"""

from __future__ import annotations

import contextlib
import http.client
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from hearth.world import Refused

CLAUDE_SHARE = re.compile(r"https://claude\.ai/share/([0-9a-f-]{36})/?")
CHATGPT_SHARE = re.compile(r"https://(?:chatgpt\.com|chat\.openai\.com)/share/([0-9a-f-]{36})/?")
SHARED_AT_MOST = 48 * 2**20


@dataclass(frozen=True)
class Turn:
    """One thing said: a record as its place keeps it, or, once `merged`, all an agent said in a row."""

    theirs: bool
    """Whether the person said it, rather than the agent."""
    text: str
    at: str | None = None
    ids: tuple[str, ...] = ()
    model: str | None = None


@dataclass(frozen=True)
class Conversation:
    had_in: str
    """Where, as its people would say it: `Claude Code`."""
    record: str
    """What says what was said: `shared`, its share page, which hearth read itself; `sent`, a file, as whoever brought it
    gave it; `typed`, their word alone."""
    pieces: tuple[Turn, ...]
    title: str = ""
    key: str | None = None
    """What says it's the same one, brought again."""

    @property
    def service(self) -> str:
        """Whose agent it was with, as one word."""
        return {"claude.ai": "claude", "Claude Code": "claude", "ChatGPT": "chatgpt", "Codex": "codex"}.get(
            self.had_in, "agent"
        )

    @property
    def named(self) -> str:
        """What to call it: its title there, or how it began."""
        if self.title.strip():
            return self.title
        words = next((p.text for p in self.pieces if p.theirs), "A conversation").split()
        return " ".join(words[:10]) + ("…" if len(words) > 10 else "")

    @property
    def turns(self) -> list[Turn]:
        return merged(self.pieces)

    def after(self, had: Sequence[str]) -> list[Turn] | None:
        """What was said past the pieces that are here already, or None if it doesn't go on from those: part of it was
        edited since, say, so it went another way."""
        ids = [i for p in self.pieces for i in p.ids]
        if list(had) == ids[: len(had)] and len(set(ids)) == len(ids) == len(self.pieces):
            return merged(self.pieces[len(had) :])
        return [] if ids and ids == list(had)[: len(ids)] else None  # an earlier copy of it holds nothing new


def merged(pieces: Iterable[Turn]) -> list[Turn]:
    """An agent's pieces in a row as one reply."""
    found: list[Turn] = []
    for piece in pieces:
        if found and not piece.theirs and not found[-1].theirs:
            last = found[-1]
            text = "\n\n".join(t for t in (last.text, piece.text) if t)
            found[-1] = replace(last, text=text, ids=last.ids + piece.ids, model=piece.model or last.model)
        else:
            found.append(piece)
    return found


def made(had_in: str, record: str, pieces: Iterable[Turn], *, title: object = None, key: object = None) -> Conversation:
    """A conversation of whatever in it says something."""
    kept = tuple(replace(p, text=p.text.strip()) for p in pieces if p.text.strip())
    if not kept:
        msg = "nobody said anything in that, or hearth can't tell what they said"
        raise Refused(msg, 422)
    whole = key is not None and all(p.ids for p in kept)
    return Conversation(had_in, record, kept, str(title or ""), f"{had_in}: {key}" if whole else None)


# From a share link.


def shared(url: str) -> Conversation:
    """A conversation in claude.ai or ChatGPT, from the link its Share button makes."""
    if found := CLAUDE_SHARE.fullmatch(url.strip()):
        path = f"/api/chat_snapshots/{found[1]}?rendering_mode=messages&render_all_tools=true"
        return of_claude(page("claude.ai", path), "shared")
    if found := CHATGPT_SHARE.fullmatch(url.strip()):
        return of_chatgpt(page("chatgpt.com", f"/backend-api/share/{found[1]}"), "shared")
    msg = "a link is what Share makes in claude.ai or ChatGPT, `https://claude.ai/share/…`. From Claude Code or Codex, send the session's file"
    raise Refused(msg, 422)


def asked_for(host: str, path: str) -> tuple[int, dict[str, str], bytes]:
    """What a share page answers."""
    asking = http.client.HTTPSConnection(host, timeout=30)
    try:
        asking.request("GET", path, headers={"Accept": "application/json", "User-Agent": "hearth"})
        answer = asking.getresponse()
        return answer.status, {k.lower(): v for k, v in answer.getheaders()}, answer.read(SHARED_AT_MOST + 1)
    finally:
        asking.close()


def page(host: str, path: str) -> dict[str, Any]:
    try:
        status, headers, body = asked_for(host, path)
    except (OSError, http.client.HTTPException) as why:
        msg = f"{host} couldn't be reached: {why}"
        raise Refused(msg, 502) from None
    if "cf-mitigated" in headers:  # it asks whether it's a person, and hearth isn't one
        msg = (
            f"{host} is asking for a person just now, which hearth isn't. Try again in a while, or whoever shared it can open "
            f"https://{host}{path} in their browser, save what it shows, and send that as a file"
        )
        raise Refused(msg, 502)
    if status in {401, 403, 404, 410}:
        msg = f"{host} doesn't show that conversation: it isn't shared, or isn't any more"
        raise Refused(msg, 422)
    found = None
    if status == 200 and len(body) <= SHARED_AT_MOST:
        with contextlib.suppress(ValueError):
            found = json.loads(body)
    if not isinstance(found, dict):
        msg = f"{host} answered with something other than the conversation ({status})"
        raise Refused(msg, 502)
    return found


def of_claude(told: dict[str, Any], record: str) -> Conversation:
    pieces = []
    for message in sorted(told.get("chat_messages") or [], key=lambda m: int(m.get("index") or 0)):
        blocks = [b for b in message.get("content") or [] if isinstance(b, dict)]
        texts = [str(b.get("text") or "") for b in blocks if b.get("type") == "text"] or [
            str(message.get("text") or "")
        ]
        texts += [
            f"(attached: {f.get('file_name') or 'a file'})"
            for which in ("attachments", "files")
            for f in message.get(which) or []
            if isinstance(f, dict)
        ]
        said = "\n\n".join(t for t in texts if t.strip())
        id_ = message.get("uuid")
        pieces.append(
            Turn(message.get("sender") == "human", said, message.get("created_at"), (str(id_),) if id_ else ())
        )
    key = told.get("conversation_uuid") or told.get("uuid")
    return made("claude.ai", record, pieces, title=told.get("snapshot_name") or told.get("name"), key=key)


def of_chatgpt(told: dict[str, Any], record: str) -> Conversation:
    """The branch that was shown: an edited question leaves its first version beside it."""
    mapping, node = told.get("mapping") or {}, told.get("current_node")
    chain: list[str] = []
    while isinstance(node, str) and node in mapping and node not in chain:
        chain.append(node)
        node = mapping[node].get("parent")
    pieces = []
    for id_ in reversed(chain):
        message = mapping[id_].get("message") or {}
        about, content = message.get("metadata") or {}, message.get("content") or {}
        role = (message.get("author") or {}).get("role")
        if about.get("is_visually_hidden_from_conversation") or role not in {"user", "assistant"}:
            continue
        if role == "assistant" and (message.get("recipient") or "all") != "all":
            continue  # what it asked of a tool
        if content.get("content_type") not in {"text", "multimodal_text"}:
            continue
        said = "\n\n".join(p if isinstance(p, str) else "(attached: a file)" for p in content.get("parts") or [])
        when = message.get("create_time")
        at = datetime.fromtimestamp(when, UTC).isoformat(timespec="seconds") if when else None
        pieces.append(Turn(role == "user", said, at, (id_,), about.get("model_slug")))
    key = told.get("backing_conversation_id") or told.get("conversation_id")
    return made("ChatGPT", record, pieces, title=told.get("title"), key=key)


# From a file.


def in_a_file(data: bytes) -> Conversation:
    """A conversation from what its place keeps of it: the session file of Claude Code or Codex, or what claude.ai's or
    ChatGPT's share page is made from."""
    text = data.decode(errors="replace").strip()
    try:
        whole = json.loads(text)
    except ValueError:
        whole = None
    if isinstance(whole, dict) and "chat_messages" in whole:
        return of_claude(whole, "sent")
    if isinstance(whole, dict) and "mapping" in whole:
        return of_chatgpt(whole, "sent")
    records = []
    for line in text.split("\n"):
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    records = [r for r in records if isinstance(r, dict)]
    if any(r.get("type") in {"session_meta", "event_msg", "response_item"} for r in records[:20]):
        return of_codex(records)
    if any("sessionId" in r for r in records[:50]):
        return of_claude_code(records)
    msg = (
        "that isn't a conversation as hearth knows them: a session's file from Claude Code or Codex (`.jsonl`), or the JSON "
        "behind a share page of claude.ai's or ChatGPT's"
    )
    raise Refused(msg, 422)


def of_claude_code(records: Sequence[dict[str, Any]]) -> Conversation:
    session = next((r["sessionId"] for r in records if r.get("sessionId")), None)
    titles = [r.get("aiTitle") or r.get("summary") for r in records if r.get("type") in {"ai-title", "summary"}]
    pieces = []
    for record in shown_branch(records):
        record = unqueued(record)  # noqa: PLW2901
        message = record.get("message") or {}
        content = message.get("content")
        if record.get("isSidechain") or record.get("isMeta") or record.get("isCompactSummary"):
            continue
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        texts = [content] if isinstance(content, str) else [str(b.get("text") or "") for b in blocks]
        said = "\n\n".join(t for t in texts if t.strip())
        id_ = (str(record["uuid"]),) if record.get("uuid") else ()
        if record.get("type") == "user" and by_a_person(record, said):
            pieces.append(Turn(True, typed(said), record.get("timestamp"), id_))
        elif (
            record.get("type") == "assistant" and message.get("model") != "<synthetic>"
        ):  # what went wrong, not a reply
            pieces.append(Turn(False, said, record.get("timestamp"), id_, message.get("model")))
    return made("Claude Code", "sent", pieces, title=next((t for t in reversed(titles) if t), None), key=session)


def unqueued(record: dict[str, Any]) -> dict[str, Any]:
    """What was typed while the agent was in the middle of something, as anything typed is kept: Claude Code gives it to
    the agent with what its tools answer, and keeps it only as that."""
    queued = record.get("attachment") or {}
    if record.get("type") != "attachment" or queued.get("type") != "queued_command":
        return record
    by_person = queued.get("commandMode") == "prompt" and (queued.get("origin") or {}).get("kind") == "human"
    if not by_person or queued.get("isMeta"):
        return record
    return {**record, "type": "user", "origin": queued["origin"], "message": {"content": queued.get("prompt")}}


def shown_branch(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The records the session went on from, in order. Its file is a tree: an earlier message edited, or gone back to,
    starts a branch beside the first, and the last thing said is on the one that counts. After a compaction, the way
    back is by `logicalParentUuid`."""
    if not any("parentUuid" in r for r in records):
        return list(records)
    by_id = {r["uuid"]: r for r in records if r.get("uuid")}
    said = [r for r in records if r.get("type") in {"user", "assistant"} and r.get("uuid") and not r.get("isSidechain")]
    at, chain, seen = (said[-1] if said else None), [], set()
    while at is not None and at["uuid"] not in seen:
        seen.add(at["uuid"])
        chain.append(at)
        at = by_id.get(at.get("parentUuid") or at.get("logicalParentUuid"))
    return chain[::-1]


def by_a_person(record: dict[str, Any], said: str) -> bool:
    """Whether a person said it, and not Claude Code in their place, as it says of a background task that ended, say.
    Older files only show that in what's said."""
    origin = record.get("origin") or {}
    if record.get("promptSource") == "system" or origin.get("kind") not in {None, "human"}:
        return False
    return not said.lstrip().startswith("<task-notification>")


def typed(text: str) -> str:
    """What someone typed, without what Claude Code puts around it."""
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.DOTALL)
    if re.search(r"<(local-command|bash)-std(out|err)>", text):
        return ""
    if command := re.search(r"<command-name>(.*?)</command-name>", text, re.DOTALL):
        given = re.search(r"<command-args>(.*?)</command-args>", text, re.DOTALL)
        return f"{command[1].strip()} {given[1].strip() if given else ''}".strip()
    text = re.sub(r"<bash-input>(.*?)</bash-input>", r"! \1", text, flags=re.DOTALL).strip()
    return "" if text.startswith("[Request interrupted by user") else text


def of_codex(records: Sequence[dict[str, Any]]) -> Conversation:
    """What was typed and said, as Codex keeps each once it's whole. Older files have them as plain events."""
    session = next(((r.get("payload") or {}).get("id") for r in records if r.get("type") == "session_meta"), None)
    pieces, older = [], []
    for n, record in enumerate(records):
        payload, at = record.get("payload") or {}, record.get("timestamp")
        if record.get("type") != "event_msg":
            continue
        item = payload.get("item") or {}
        if payload.get("type") == "item_completed" and item.get("type") in {"UserMessage", "AgentMessage"}:
            said = "\n\n".join(str(b.get("text") or "") for b in item.get("content") or [] if isinstance(b, dict))
            id_ = (str(item["id"]),) if item.get("id") else ()
            pieces.append(Turn(item["type"] == "UserMessage", said, at, id_))
        elif payload.get("type") in {"user_message", "agent_message"}:
            said = str(payload.get("message") or "")
            older.append(Turn(payload["type"] == "user_message", said, at, (f"line {n}",)))
    return made("Codex", "sent", pieces or older, key=session)


# From memory.


def typed_up(turns: object, *, title: object = None, had_in: object = None) -> Conversation:
    """A conversation as an agent typed it up: a claim about what was said, and shown as one."""
    pieces = []
    for turn in turns if isinstance(turns, list) else []:
        who = turn.get("who") if isinstance(turn, dict) else None
        if who not in {"person", "agent"} or not str(turn.get("text") or "").strip():
            msg = 'each turn is `{"who": "person", "text": "…"}`, or `"agent"`, with `at` if you know when'
            raise Refused(msg, 422)
        pieces.append(Turn(who == "person", str(turn["text"]), str(turn["at"]) if turn.get("at") else None))
    where = " ".join(str(had_in or "").split())[:60]
    return made(where or "another place", "typed", pieces, title=title)
