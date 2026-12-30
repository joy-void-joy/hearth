"""The models someone may be started on, as Claude Code and Codex in rooms say they have them.

Each says so as an agent's session starts: Claude Code as it begins (what `get_server_info` gives), and Codex as it's
asked how hard their model may think (`model/list`). wick keeps the latest each said (`Store.keep_models`), for
`/spawn` to list as someone types. Where nothing's kept of one yet, as wick first starts, it's asked as wick does, in the
room `wick check` uses (`Hub.ask_for_models`). Whatever else is typed is passed on as it is, for Claude Code or Codex
to take or refuse.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from wick.config import EFFORTS, harness_of

LISTED_AT_MOST = 25
"""How many choices Discord lists as someone types."""

CHOICE_AT_MOST = 100
"""How many characters Discord shows of each."""


@dataclass(frozen=True)
class Model:
    id: str
    """What they're started on: in full, never an alias like `opus`, so they stay on the model they began on."""
    harness: str
    """What said it has it, and runs it: `claude` or `codex`."""
    name: str
    about: str
    efforts: tuple[tuple[str, str], ...]
    """How hard it may think, each with what's said of it: none, for a model that takes no effort."""


def of_claude(info: object) -> list[Model]:
    """The models Claude Code says it has as it begins, each once. Its `default` is left out: it's Claude Code's,
    not hearth's, and the same model is listed by its own name too."""
    listed = info.get("models") if isinstance(info, dict) else None
    found: dict[str, Model] = {}
    for each in listed if isinstance(listed, list) else []:
        if not isinstance(each, dict) or each.get("value") == "default":
            continue
        id_ = str(each.get("resolvedModel") or each.get("value") or "").strip()
        if not id_ or id_ in found:
            continue
        levels = each.get("supportedEffortLevels") if each.get("supportsEffort") else None
        name, about = named(str(each.get("displayName") or id_), str(each.get("description") or ""))
        found[id_] = Model(
            id=id_,
            harness="claude",
            name=name,
            about=about,
            efforts=tuple((str(level), "") for level in levels or ()),
        )
    return list(found.values())


def named(name: str, about: str) -> tuple[str, str]:
    """A model's name and what's said of it, as Claude Code gives them: by some logins `Sonnet`, and `Sonnet 5.6 · Most
    efficient…`, with the version only in what's said, where it's taken to be the name."""
    head, dot, rest = about.partition(" · ")
    if dot and head.lower().startswith(name.lower()):
        return head, rest
    return name, about


def of_codex(listed: object) -> list[Model]:
    """The models Codex says it has, but those it hides."""
    found: list[Model] = []
    for each in listed if isinstance(listed, list) else []:
        if not isinstance(each, dict) or each.get("hidden") or not each.get("model"):
            continue
        efforts = each.get("supportedReasoningEfforts") or []
        found.append(
            Model(
                id=str(each["model"]),
                harness="codex",
                name=str(each.get("displayName") or each["model"]),
                about=str(each.get("description") or ""),
                efforts=tuple(
                    (str(e["reasoningEffort"]), str(e.get("description") or ""))
                    for e in efforts
                    if isinstance(e, dict) and e.get("reasoningEffort")
                ),
            )
        )
    return found


def cut(text: str) -> str:
    """One line, as much of it as Discord shows of a choice."""
    line = " ".join(text.split())
    return line if len(line) <= CHOICE_AT_MOST else line[: CHOICE_AT_MOST - 1].rstrip() + "…"


def listed_as(model: Model | None, id_: str, *, default: bool) -> str:
    """How a model is listed: its name and id, whether it's hearth's default or runs on Codex, and what's said of it."""
    head = f"{model.name} ({id_})" if model and model.name.lower() != id_.lower() else id_
    notes = [*(["hearth's default"] if default else []), *(["on Codex"] if harness_of(id_) == "codex" else [])]
    about = model.about if model else ""
    return cut(f"{head}{''.join(f', {n}' for n in notes)}{f': {about}' if about else ''}")


def to_offer(known: Sequence[Model], typed: str, default: str) -> list[tuple[str, str]]:
    """The models `/spawn` lists for what's typed so far, each as it's listed and its id: hearth's default first, then
    Claude Code's and Codex's, as each listed them."""
    wanted = typed.strip().lower()
    by_id = {m.id: m for m in known}
    ids = [default, *(m.id for m in known if m.id != default)]
    listings = [(listed_as(by_id.get(id_), id_, default=id_ == default), id_) for id_ in ids]
    return [(listed, id_) for listed, id_ in listings if wanted in listed.lower()][:LISTED_AT_MOST]


def meant(known: Sequence[Model], given: str, default: str) -> str:
    """The id of the model `given` names: by its id, its name, or as `/spawn` lists it. Discord sends what's listed,
    not the id, when what was chosen isn't among what's listed by the time it's sent. Whatever names none is passed on
    as it's given."""
    wanted = given.strip()
    by_id = {m.id: m for m in known}
    for id_ in [default, *by_id]:
        model = by_id.get(id_)
        names = [id_, listed_as(model, id_, default=id_ == default), *([model.name] if model else [])]
        if wanted.lower() in (n.lower() for n in names):
            return id_
    return wanted


def efforts_to_offer(known: Sequence[Model], model: str, typed: str) -> list[tuple[str, str]]:
    """How hard `model` may think, as `/spawn` lists it for what's typed so far: as Claude Code or Codex said, if it
    did, or else each that what runs it takes. Each as it's listed, and the effort."""
    wanted = typed.strip().lower()
    takes = EFFORTS[harness_of(model)]
    found = next((m for m in known if m.id == model), None)
    efforts = found.efforts if found is not None else tuple((e, "") for e in takes)
    return [
        (cut(f"{effort}: {about}" if about else effort), effort)
        for effort, about in efforts
        if effort in takes and wanted in effort
    ][:LISTED_AT_MOST]
