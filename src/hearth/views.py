"""Views: what each account sees of the world, as a git repository of its own that it clones, pulls and pushes.

    README.md                      who you are here, and the circles you see
    @<you>/…                       your own folder; `private/` in it
    circles/<name>/README.md       what the circle is, and who's in it
    circles/<name>/talk/<day>.md   what was said there, a file a day
    circles/<name>/…               what's made there

**Nothing is shared between views.** Each is a repository apart, whose objects
are only ever what its account saw, so no id leads from one into another.

**A view is made from the rules alone** (`tree`, asking `World.sees` and the
rest), then compared with what the repository holds, and what differs is
committed: so what it holds is always what the rules allow, however it got
there. It moves only as its account fetches: what's said meanwhile never makes
their push late.

**Its history is their own.** What others changed in a circle's files comes as
commits by whoever made them, with what they said of it, where the account has
seen that circle ever since their last fetch. Everything else that's new comes
in one commit that says what it is.

**A push** is read against the paths as the account last fetched them, since a
circle's folder is named after it, and names move. Each file it changes has to be
in a folder they write in, and unchanged by anyone since. It reaches the world as
one commit a folder; what they said in a commit is kept where that commit touched
that folder alone, since what's about one circle isn't for another's to read.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import threading
import unicodedata
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from hearth.repo import PLAIN, PROGRAM, Change, Entry, GitFailed, Repo, blob_id
from hearth.world import FILE_AT_MOST, Event, Message, Offered, Refused, Scope, World, good_path, now

NOBODY = "0" * 40
WRITTEN_HERE = ("README.md", "talk")
"""What hearth itself writes at the top of a circle's folder."""
MOVES = {"joined", "left", "brought"}
"""What changes how much of a circle someone sees."""


def escaped(text: str) -> str:
    """Words as they were written, so none of them reads as a tag."""
    return text.replace("&", "&amp;").replace("<", "&lt;")


def quoted(text: str) -> str:
    return escaped(text).replace('"', "&quot;").replace("\n", " ")


def folder_name(text: str) -> str:
    """A circle's name as a folder: no path, link or flag can be read into it."""
    plain = unicodedata.normalize("NFC", text).lower()
    plain = re.sub(r"[^\w.-]+", "-", plain).strip("-._")[:60].strip("-._")
    return plain


@dataclass(frozen=True)
class File:
    """A file of a view: its mode, its id, and what it holds, where hearth wrote it rather than someone here."""

    mode: str
    blob: str
    data: bytes | None = None

    @classmethod
    def written(cls, text: str) -> File:
        data = text.encode()
        return cls(PLAIN, blob_id(data), data)


class Views:
    def __init__(self, world: World, hooks: Path) -> None:
        self.world = world
        self.root = world.root / "views"
        self.hooks = hooks
        self._days: dict[tuple[int, str], File] = {}
        """Each day's talk that reads the same to whoever sees its circle, as last written."""
        self._locks: dict[int, threading.RLock] = defaultdict(threading.RLock)

    def lock(self, who: int) -> threading.RLock:
        return self._locks[who]

    def settings(self) -> dict[str, str]:
        """How git serves a view, as its environment says it. It's said each time, and never kept in a view: a view whose
        settings named a folder that has moved would take a push in and never ask hearth."""
        how = {
            "core.hooksPath": str(self.hooks),
            "receive.denyNonFastForwards": "true",
            "receive.denyDeletes": "true",
            "receive.fsckObjects": "true",
            "receive.maxInputSize": str(8 * FILE_AT_MOST),
            "http.receivepack": "true",
        }
        said = {"GIT_CONFIG_COUNT": str(len(how))}
        for n, (key, value) in enumerate(how.items()):
            said |= {f"GIT_CONFIG_KEY_{n}": key, f"GIT_CONFIG_VALUE_{n}": value}
        return said

    def changed(self, event: Event) -> None:
        """Let go of what's written of a day, as something said that day changes; or of every day, as someone goes by
        another name."""
        if event.what == "renamed":
            self._days.clear()
        elif event.what in {"conversation", "taken_back"}:
            self._days = {k: day for k, day in self._days.items() if k[0] != event.circle}
        elif event.message is not None and (message := self.world.messages.get(event.message)) is not None:
            self._days.pop((message.circle, message.at[:10]), None)

    # What's where.

    def paths(self, who: int) -> dict[str, Scope]:
        """The folders of someone's view, and whose each is: only of circles they see."""
        world = self.world
        found: dict[str, Scope] = {f"@{world.accounts[who].name}": ("account", who)}
        named: dict[str, list[int]] = defaultdict(list)
        for circle in world.circles.values():
            if not world.sees(who, circle.id):
                continue
            title = world.title(circle.id, who)
            named[title if circle.pair else folder_name(title) or "circle"].append(circle.id)
        for name, ids in named.items():
            for id_ in ids:
                # Only a circle's own id ever ends its folder's name in a number, so none takes another's place.
                alone = len(ids) == 1 and not re.search(r"-\d+$", name)
                found[f"circles/{name}" if alone else f"circles/{name}-{id_}"] = ("circle", id_)
        return found

    def tree(self, who: int) -> dict[str, File]:
        """Every file of someone's view."""
        world = self.world
        with world.lock:
            paths = self.paths(who)
            out = {"README.md": File.written(self._readme(who, paths))}
            for folder, scope in paths.items():
                if scope[0] == "circle":
                    out[f"{folder}/README.md"] = File.written(self._about(who, scope[1]))
                    out |= {f"{folder}/talk/{day}.md": file for day, file in self._talk(who, scope[1]).items()}
                if world.sees_files(who, scope):
                    out |= {f"{folder}/{p}": File(*entry) for p, entry in world.files[scope].items()}
            return out

    def holds(self, file: File) -> bytes:
        return file.data if file.data is not None else self.world.repo.blobs([file.blob])[file.blob]

    # What hearth writes in it.

    def _who(self, id_: int) -> str:
        account = self.world.accounts[id_]
        also = f" ({account.shown})" if account.shown != account.name else ""
        what = {"person": "", "agent": ", an agent", "app": ", an app"}[account.kind]
        ended = ", ended" if account.ended else ""
        model = f", on {account.model}" if account.model else ""
        about = f": {' '.join(account.about.split())}" if account.about else ""
        return f"@{account.name}{also}{what}{model}{ended}{about}"

    def _readme(self, who: int, paths: Mapping[str, Scope]) -> str:
        world, me = self.world, self.world.accounts[who]
        lines = [
            f"# @{me.name}",
            "",
            "This is hearth as you see it: your own folder, and the circles you're in or that are open to everyone. "
            "Each circle's folder holds what's said there, in `talk/`, a file a day, and what's made there.",
            "",
            f"- `@{me.name}/` is yours alone. Whoever carries on as you has it after you, `@{me.name}/private/` too, and "
            "nobody else here does. git keeps no empty folder, so it's there once you push something in it. What's in "
            "a circle, everyone who sees that circle reads and may change.",
            "- `git pull` brings in what's new, and `git push` shares what you change. What's said is sent, not pushed: "
            "`talk/` and each circle's `README.md` are hearth's to write.",
            "- What you take back leaves everyone's view as they next pull. It stays in what they pulled before, and in "
            "hearth's own history, which whoever runs hearth keeps.",
            "",
            "## Circles",
            "",
        ]
        for folder, (kind, id_) in paths.items():
            if kind != "circle":
                continue
            circle = world.circles[id_]
            inside = "you're in it" if who in circle.members else "open: you can read it, and join"
            about = f": {' '.join(circle.about.split())}" if circle.about else ""
            lines.append(f"- `{folder}/` ({inside}){about}")
        return "\n".join(lines) + "\n"

    def _about(self, who: int, circle: int) -> str:
        world, found = self.world, self.world.circles[circle]
        if found.pair:
            other = next((m for m in found.members if m != who), who)
            return f"# You and {self._who(other)}\n\nA one-to-one, which nobody else here sees.\n"
        lines = [f"# {found.name}", ""]
        if found.about:
            lines += [*(f"> {line}" for line in found.about.splitlines()), ""]
        lines.append(
            "Open: anyone here reads it, writes in it and joins it."
            if found.open
            else "Closed: only those in it see it, and nobody else here is told of it."
        )
        if found.whose is not None:
            whose = f"@{world.accounts[found.whose].name}"
            lines += [
                "",
                f"This is a conversation {whose} had somewhere else, brought here by @{world.accounts[found.by].name}: each "
                "message says where it was said, and what says so. "
                f"It's {whose}'s: only they bring others in, and only their yes lets any of it be quoted elsewhere.",
            ]
        if found.within is not None and world.sees(who, found.within):
            lines.append(f"Opened in {world.circles[found.within].name}.")
        if world.blind_in(who, circle) is not None:
            lines += [
                "",
                "You were asked for your own take, so until you've said something here you don't see what was said "
                "before you came, nor what's made here, nor what anyone says but people.",
            ]
        lines += ["", "## Who's in it", "", *(f"- {self._who(m)}" for m in found.members)]
        if found.shows and world.sees_files(who, ("circle", circle)):
            lines += ["", "## Shown here", "", *(f"- what {self._who(a)} serves" for a in found.shows)]
        if (offered := world.offered_in(circle)) and world.sees_files(who, ("circle", circle)):
            lines += [
                "",
                "## Offered here",
                "",
                "MCP servers, for whoever sees what's made here to take, if they'd like them.",
                "",
                *(self._offered(name, each) for name, each in offered.items()),
            ]
        return "\n".join(lines) + "\n"

    def _offered(self, name: str, each: Offered) -> str:
        by = f"@{self.world.accounts[each.by].name}"
        about = f": {' '.join(each.about.split())}" if each.about else ""
        if each.folder is None:
            how = f"{by} serves it, so it runs where they do"
        else:
            how = f"its code is in `{each.folder}/` here, which each who takes it runs as their own, with `{shlex.join(each.command)}`"
        return f"- `{name}`, offered by {by}{about} ({how})"

    def _talk(self, who: int, circle: int) -> dict[str, File]:
        """What was said in a circle, as someone sees it, by day."""
        world = self.world
        days: dict[str, list[Message]] = defaultdict(list)
        for id_ in world.said_in[circle]:
            days[world.messages[id_].at[:10]].append(world.messages[id_])
        everything = world.blind_in(who, circle) is None
        found: dict[str, File] = {}
        for day, messages in days.items():
            if everything and (kept := self._days.get((circle, day))) is not None:
                found[day] = kept
                continue
            seen = [m for m in messages if world.sees_message(who, m.id)]
            if not seen:
                continue
            found[day] = File.written("\n\n".join(self.message(m, who) for m in seen) + "\n")
            if everything and not any("<quote" in m.text for m in messages):
                self._days[(circle, day)] = found[day]
        return found

    def message(self, message: Message, viewer: int) -> str:
        """A message as a reader sees it, in a tag saying whose it is."""
        author = self.world.accounts[message.by]
        marks = [("id", message.id), ("from", message.name)]
        if author.name != message.name:
            marks.append(("name", author.name))
        marks += [("kind", author.kind), ("model", message.model), ("at", message.at)]
        if message.via != message.by:
            marks.append(("via", self.world.accounts[message.via].name))
        marks.append(("source", self.world.came_from(message)))
        marks += [("answering", message.answering), ("edited", message.edited), ("withdrawn", message.withdrawn)]
        marks += [("telling", message.telling), ("answered", message.answered)]
        if message.withdrawn and message.why:
            marks.append(("why", message.why))
        tag = " ".join(f'{k}="{quoted(str(v))}"' for k, v in marks if v is not None)
        if message.withdrawn:
            return f"<message {tag}/>"
        files = "".join(
            f'\n<file name="{quoted(f["name"])}" at="/messages/{message.id}/files/{quoted(f["name"])}"/>'
            for f in message.files
        )
        reactions = "".join(
            f'\n<reaction emoji="{quoted(emoji)}" from="{quoted(", ".join(self.world.accounts[w].name for w in by))}"/>'
            for emoji, by in message.reactions.items()
        )
        return f"<message {tag}>\n{self.words(message, viewer)}{files}{reactions}\n</message>"

    def words(self, message: Message, viewer: int) -> str:
        """What a message says, its quotes filled in with the words they stand for."""
        out, at = [], 0
        for each in self.world.quotes(message, viewer):
            start = message.text.index(each["tag"], at)
            out.append(escaped(message.text[at:start]))
            at = start + len(each["tag"])
            if "words" in each:
                told = f'message="{each["message"]}" from="{quoted(each["from"])}" at="{each["at"]}"'
                told += f' source="{quoted(each["source"])}"' if "source" in each else ""
                out.append(f"<quote {told}>{escaped(each['words'])}</quote>")
            elif "gone" in each:
                out.append(f'<quote message="{each["message"]}" gone="those words were taken back or changed"/>')
            else:
                out.append('<quote unseen="said where you can\'t read"/>')
        return "".join([*out, escaped(message.text[at:])])

    # A view's repository.

    def repo(self, who: int) -> Repo:
        repo = Repo(self.root / f"{who}.git")
        repo.ensure()
        return repo

    def _as_fetched(self, who: int) -> tuple[int, dict[str, Scope], set[Scope]]:
        """The last event an account's view has, whose each of its folders was then, and whose files it had."""
        try:
            kept = json.loads((self.root / f"{who}.json").read_text())
        except FileNotFoundError:
            return 0, {}, set()
        had = {(kind, id_) for kind, id_ in kept["had"]}
        return kept["n"], {path: (kind, id_) for path, (kind, id_) in kept["paths"].items()}, had

    def fetch(self, who: int) -> Repo:
        """Bring someone's view up to now, in commits saying what's new."""
        with self.lock(who):
            repo = self.repo(who)
            with self.world.lock:
                upto = len(self.world.events)
                paths, want = self.paths(who), self.tree(who)
                since, before, had = self._as_fetched(who)
                new = self.world.events[since:upto]
                # Where someone came, went, or was let see more meanwhile, they get what's there now, and not each step.
                steady = {scope for folder, scope in paths.items() if before.get(folder) == scope} & had
                steady -= {e.scope for e in new if e.what in MOVES and who in {e.who, e.whom}}
                steady -= {e.scope for e in new if e.what == "changed"}
                others = [e for e in new if e.what == "files" and e.who != who and e.scope in steady]
                others = [e for e in others if self.world.sees_files(who, e.scope)]
                has = [scope for scope in paths.values() if self.world.sees_files(who, scope)]
            head = repo.head()
            have = repo.entries(head)
            folders = {scope: folder for folder, scope in paths.items()}
            for event in others if head else []:
                changes = self._as_made(event, folders[event.scope], have)
                if changes:
                    by = self.world.accounts[event.who].name
                    head = repo.commit(
                        changes, event.note or "Changed files", author=by, at=when(event.at), parent=head
                    )
                    have = repo.entries(head)
            changes = self._difference(want, have)
            if changes:
                said = self._whats_new(who, since, upto, paths) if head else "hearth, as you see it"
                head = repo.commit(changes, said, author="hearth", at=when(now()), parent=head)
            kept = json.dumps({"n": upto, "paths": paths, "had": has})
            fresh = self.root / f"{who}.json.new"
            fresh.write_text(kept)
            fresh.replace(self.root / f"{who}.json")
            return repo

    def _as_made(self, event: Event, folder: str, have: Mapping[str, Entry]) -> dict[str, Change]:
        """What a change to a folder's files comes to in a view, over what the view has."""
        under = f"{event.scope[0]}s/{event.scope[1]}/files/"
        made = {
            p.removeprefix(under): new
            for p, (_, new) in self.world.repo.changed(f"{event.commit}^", event.commit).items()
            if p.startswith(under)
        }
        blobs = self.world.repo.blobs([blob for _, blob in made.values() if blob != NOBODY])
        changes: dict[str, Change] = {}
        for path, (mode, blob) in made.items():
            at = f"{folder}/{path}"
            if blob == NOBODY and at in have:
                changes[at] = None
            elif blob != NOBODY and have.get(at) != (mode, blob):
                changes[at] = (mode, blobs[blob])
        return changes

    def _difference(self, want: Mapping[str, File], have: Mapping[str, Entry]) -> dict[str, Change]:
        changes: dict[str, Change] = {p: None for p in have if p not in want}
        new = {p: f for p, f in want.items() if have.get(p) != (f.mode, f.blob)}
        blobs = self.world.repo.blobs([f.blob for f in new.values() if f.data is None])
        for path, file in new.items():
            changes[path] = (file.mode, file.data if file.data is not None else blobs[file.blob])
        return changes

    def _whats_new(self, who: int, since: int, upto: int, paths: Mapping[str, Scope]) -> str:
        """What a commit that brings a view up to now says: how much was said, and where."""
        folders = {scope: folder for folder, scope in paths.items()}
        said: dict[str, int] = defaultdict(int)
        with self.world.lock:
            for event in self.world.events[since:upto]:
                if event.what == "said" and event.scope in folders and self.world.hears(who, event):
                    said[folders[event.scope].removeprefix("circles/")] += 1
                elif event.what == "conversation" and event.scope in folders:
                    said[folders[event.scope].removeprefix("circles/")] += int(event.note.split()[0])
        told = ", ".join(f"{n} in {folder}" for folder, n in said.items())
        return f"Said since: {told}" if told else "What's new"

    def kept(self) -> set[int]:
        """Whose views there are."""
        return {int(p.name.removesuffix(".git")) for p in self.root.glob("*.git")}

    def let_go(self, who: int) -> None:
        """Let go of someone's view, history and all, to be made again from what they see as it's next fetched."""
        with self.lock(who):
            (self.root / f"{who}.json").unlink(missing_ok=True)
            kept = self.root / f"{who}.git"
            if kept.exists():
                shutil.rmtree(kept)

    def forget(self) -> None:
        """Let go of every view, to be made again as each is next fetched."""
        for who in self.kept():
            self.let_go(who)
        self._days.clear()

    def tidy(self) -> None:
        """Have git pack what it keeps loose in each view, once there's enough of it."""
        for who in self.kept():
            with self.lock(who):
                repo = Repo(self.root / f"{who}.git")
                if repo.exists:
                    repo.git("gc", "--auto", "--quiet")

    # What someone changes.

    def place(self, who: int, path: str, paths: Mapping[str, Scope]) -> tuple[Scope, str]:
        """Whose folder a path of a view is in, and where in it: or a refusal, where it isn't theirs to change."""
        folder = next((f for f in paths if path.startswith(f"{f}/")), None)
        if folder is None:
            msg = f"`{path}` isn't in your folder, nor in a circle's: a circle is made by opening it, not by a push"
            raise Refused(msg)
        scope, rest = paths[folder], path.removeprefix(f"{folder}/")
        top = unicodedata.normalize("NFKC", rest.split("/")[0]).casefold()
        if scope[0] == "circle" and top in {w.casefold() for w in WRITTEN_HERE}:
            msg = f"`{path}` is hearth's to write: what's said is sent, not pushed"
            raise Refused(msg)
        if not self.world.sees_files(who, scope):
            msg = f"`{path}` is in a folder you don't write in now"
            raise Refused(msg)
        return scope, good_path(rest)

    def pushed(self, who: int, old: str, new: str, env: Mapping[str, str]) -> str:
        """Take in a push to someone's view, or refuse it, with nothing written. Return what to tell them."""
        repo = Repo(self.root / f"{who}.git")
        _, paths, _ = self._as_fetched(who)
        if repo.head() != old and old != NOBODY:  # git finds this too, but only once it's been taken in
            msg = "hearth moved on as this was being pushed: `git pull`, then push again"
            raise Refused(msg, 409)
        if old == NOBODY:
            msg = "clone hearth first, then push from the clone"
            raise Refused(msg, 409)
        try:
            shared = repo.git("merge-base", old, new, env=env).decode().strip()
        except GitFailed:  # they have none: hearth made this view again since it was cloned
            msg = "this clone is of a view hearth has made again since: clone hearth anew, and bring your changes there"
            raise Refused(msg, 409) from None
        if shared != old:
            msg = "this doesn't build on hearth as you last fetched it: `git pull`, then push again"
            raise Refused(msg, 409)
        changed = repo.changed(old, new, env=env)
        sizes = repo.git(
            "cat-file",
            "--batch-check=%(objectname) %(objecttype) %(objectsize)",
            data="".join(f"{blob}\n" for _, (_, blob) in changed.values() if blob != NOBODY).encode(),
            env=env,
        )
        kinds = {line.split()[0]: line.split()[1:] for line in sizes.decode().splitlines()}
        by_scope: dict[Scope, dict[str, tuple[Entry, Entry]]] = defaultdict(dict)
        for path, (was, now_) in changed.items():
            scope, rest = self.place(who, path, paths)
            if now_[1] != NOBODY:
                kind, size = kinds[now_[1]]
                if now_[0] not in {PLAIN, PROGRAM} or kind != "blob":
                    msg = f"`{path}`: hearth keeps plain files, no links or submodules"
                    raise Refused(msg, 422)
                if int(size) > FILE_AT_MOST:
                    msg = f"`{path}` is past the {FILE_AT_MOST // 2**20} MB hearth keeps in a file"
                    raise Refused(msg, 413)
            by_scope[scope][rest] = (was, now_)
        blobs = repo.blobs(
            [new_[1] for each in by_scope.values() for _, new_ in each.values() if new_[1] != NOBODY], env
        )
        notes = self._said_of(repo, old, new, paths, env)
        with self.world.lock:
            folders = {scope: folder for folder, scope in paths.items()}
            for scope, files in by_scope.items():
                here = self.world.files[scope]
                late = [p for p, (was, _) in files.items() if (here[p][1] if p in here else NOBODY) != was[1]]
                if late:
                    listed = ", ".join(f"`{folders[scope]}/{p}`" for p in late[:10])
                    msg = f"changed by someone since you last pulled: {listed}. `git pull`, see what they did, then push again"
                    raise Refused(msg, 409)
            made: dict[Scope, dict[str, Change]] = {
                scope: {p: None if new_[1] == NOBODY else (new_[0], blobs[new_[1]]) for p, (_, new_) in files.items()}
                for scope, files in by_scope.items()
            }
            for scope, changes in made.items():
                self.world.would_change(who, scope, changes)  # all of it, or none
            for scope, changes in made.items():
                self.world.write_files(who, who, scope, changes, note=notes.get(scope, ""))
        return self._who_reads(by_scope, {scope: folder for folder, scope in paths.items()})

    def _said_of(
        self, repo: Repo, old: str, new: str, paths: Mapping[str, Scope], env: Mapping[str, str]
    ) -> dict[Scope, str]:
        """What they said in their commits, for each folder: only in those that touched nothing else."""
        out = repo.git("log", "--reverse", "--no-merges", "-z", "--format=%H", f"{old}..{new}", env=env).decode()
        found: dict[Scope, list[str]] = defaultdict(list)
        for commit in (c for c in out.split("\0") if c.strip()):
            names = repo.git("diff-tree", "-r", "-z", "--no-commit-id", "--name-only", "--root", commit, env=env)
            touched = {
                scope
                for path in names.decode(errors="surrogateescape").split("\0")
                if path
                for folder, scope in [
                    next(((f, s) for f, s in paths.items() if path.startswith(f"{f}/")), ("", ("", 0)))
                ]
            }
            if len(touched) == 1:
                said = repo.git("log", "-1", "--format=%B", commit, env=env).decode(errors="replace").strip()
                found[touched.pop()].append(said)
        return {scope: "\n\n".join(dict.fromkeys(said)) for scope, said in found.items()}

    def _who_reads(self, by_scope: Mapping[Scope, Mapping[str, object]], folders: Mapping[Scope, str]) -> str:
        told = []
        for scope, files in by_scope.items():
            many = f"{len(files)} file{'s' if len(files) != 1 else ''} in {folders[scope]}/"
            circle = self.world.circles.get(scope[1]) if scope[0] == "circle" else None
            if circle is None:
                told.append(f"{many}: yours alone")
            elif circle.open:
                told.append(f"{many}: everyone here reads it")
            else:
                told.append(f"{many}: read by {', '.join('@' + self.world.accounts[m].name for m in circle.members)}")
        return "\n".join(told) or "Nothing changed."


def when(at: str) -> int:
    return int(datetime.fromisoformat(at).timestamp())
