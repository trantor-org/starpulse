"""Milestone records on the native board: Backlog.md's `milestones/m-N - slug.md` files.

A file holds `id` and `title` in its front matter and, under `## Description`, the sections a milestone is read by:
`## Outcome`, `## Spec`, `## ADRs` and `## Retro`. `Spec` and `ADRs` are bullet lines, one entry each. The file's name is
`<id> - <title as a slug>.md`, and an archived milestone is the same file under `archive/milestones/`. A section these
verbs do not name, and prose before the first heading, are kept as they are when a milestone is edited.
"""

import json
import os
import re
import threading
import uuid
from collections.abc import Callable, Collection, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from starpulse.board.adapters import item_uuid
from starpulse.board.model.seam import (
    RETRO_MARKER,
    MilestoneArchiver,
    MilestoneCreator,
    MilestoneEditor,
    MilestoneLister,
    MilestoneReader,
    MilestoneRestorer,
    Written,
)
from starpulse.board.adapters.native_scan import _split

#: The sections a milestone is composed of, in the order they are written, and the detail each takes.
_ORDER = (("Outcome", "outcome"), ("Spec", "specs"), ("ADRs", "adrs"), ("Retro", "retro"))
_LISTS = {"specs", "adrs"}
_DETAILS = {field for _, field in _ORDER}
_HEADING = re.compile(r"^## (.+?)[ \t]*$", re.M)
_DESCRIPTION = re.compile(r"^## Description[ \t]*$", re.M)


def _description(body: str) -> str:
    heading = _DESCRIPTION.search(body)
    return body[heading.end() :].strip() if heading else ""


def sections(description: str) -> dict[str, str]:
    """The text under each `## ` heading of a milestone's description, trimmed, in file order; prose before the first is `""`."""
    found = list(_HEADING.finditer(description))
    preface = description[: found[0].start() if found else None].strip()
    return {"": preface} | {
        heading[1]: description[heading.end() : following.start() if following else None].strip()
        for heading, following in zip(found, [*found[1:], None], strict=False)
    }


def _bullets(text: str) -> list[str]:
    return [line[2:].strip() for line in text.splitlines() if line.startswith("- ") and line[2:].strip()]


@lru_cache(maxsize=512)
def _parsed(path: Path, mtime_ns: int, size: int) -> tuple[dict, str] | None:
    """A milestone file's front matter and body; None for a file with no id.

    Keyed by the file's modification time and size, so a file read twice unchanged is parsed once and a rewrite is read anew.
    """
    frontmatter, body = _split(path.read_text())
    return (frontmatter, body) if isinstance(frontmatter, dict) and str(frontmatter.get("id") or "").strip() else None


def _files(root: Path, folder: str = "milestones") -> list[tuple[Path, dict, str]]:
    """Each milestone's file under `folder` with its front matter and body, by ascending number."""
    found = []
    for path in (root / folder).glob("m-*.md"):
        try:
            stat = path.stat()
            parsed = _parsed(path, stat.st_mtime_ns, stat.st_size)
        except OSError:
            continue  # moved or removed while looking
        if parsed is not None:
            found.append((path, *parsed))
    return sorted(found, key=lambda file: int(re.sub(r"\D", "", str(file[1]["id"])) or 0))


def _find(root: Path, milestone: str, folder: str = "milestones") -> tuple[Path, dict, str] | None:
    return next((file for file in _files(root, folder) if str(file[1]["id"]).strip() == milestone), None)


def _record(frontmatter: dict, body: str, archived: bool = False) -> dict[str, Any]:
    description = _description(body)
    found = sections(description)
    return {
        "id": str(frontmatter["id"]).strip(),
        "title": str(frontmatter.get("title") or ""),
        "outcome": found.get("Outcome", ""),
        "specs": _bullets(found.get("Spec", "")),
        "adrs": _bullets(found.get("ADRs", "")),
        "retro": found.get("Retro", ""),
        "description": description,
        "archived": archived,
    }


def prose(description: str) -> str:
    """A milestone description's text outside the sections it is read by: the prose before the first heading, then each
    other section under its own heading."""
    kept = {name: text for name, text in sections(description).items() if name not in {n for n, _ in _ORDER}}
    return "\n\n".join(f"## {name}\n\n{text}".strip() if name else text for name, text in kept.items() if name or text)


def filed(root: Path) -> list[dict[str, Any]]:
    """Every milestone file's record, the open ones then the archived, with the `uuid` its front matter holds."""
    return [
        {**_record(frontmatter, body, archived=folder != "milestones"), "uuid": str(frontmatter.get("uuid") or "")}
        for folder in ("milestones", "archive/milestones")
        for _, frontmatter, body in _files(root, folder)
    ]


def lister(root: Path) -> MilestoneLister:
    """A board reader of every open milestone under `milestones/`, by ascending number."""
    return lambda: [_record(frontmatter, body) for _, frontmatter, body in _files(root)]


def reader(root: Path) -> MilestoneReader:
    """A board reader of one milestone's record, an archived milestone's included, or None."""

    def read(milestone: str, /) -> dict[str, Any] | None:
        if found := _find(root, milestone):
            return _record(found[1], found[2])
        found = _find(root, milestone, "archive/milestones")
        return _record(found[1], found[2], archived=True) if found else None

    return read


def _slug(title: str) -> str:
    """The file-name slug Backlog.md gives a title: lower case, runs of space as `-`, no path characters, 50 at most."""
    return re.sub(r'[<>:"/\\|?*]', "", re.sub(r"\s+", "-", title.lower()))[:50]


def _text(field: str, value: Any) -> str:
    """A detail as the text its section holds, or a ValueError naming what it must be."""
    if field in _LISTS:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{field} must be a list of text")
        return "\n".join(f"- {item.strip()}" for item in value if item.strip())
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    return value.strip()


def _render(milestone: str, title: str, sections: Mapping[str, str]) -> str:
    """A milestone file: its front matter, then each non-empty section under `## Description`."""
    body = "\n\n".join(f"## {name}\n\n{text}" if name else text for name, text in sections.items() if text)
    return (
        f"---\nid: {milestone}\nuuid: {item_uuid.mint()}\ntitle: {json.dumps(title, ensure_ascii=False)}\n---\n\n## Description\n\n"
        f"{body}{chr(10) if body else ''}"
    )


def _with_title(text: str, title: str) -> str:
    """`text` with its front matter's `title:` line set to `title`, every other front-matter line kept."""
    end = text.find("\n---", 4)
    line = f"title: {json.dumps(title, ensure_ascii=False)}"
    head, rest = text[:end], text[end:]
    replaced, count = re.subn(r"^title:.*$", lambda _: line, head, count=1, flags=re.M)
    return (replaced if count else f"{head}\n{line}") + rest


def _with_section(text: str, name: str, content: str) -> str:
    """`text` with the section `## name` set to `content` in place (the copy a read sees: the last), or removed when empty."""
    description = _DESCRIPTION.search(text)
    if description is None:
        text = f"{text.rstrip()}\n\n## Description\n"
        description = _DESCRIPTION.search(text)
    headings = list(_HEADING.finditer(text, description.end()))
    named = [i for i, heading in enumerate(headings) if heading[1] == name]
    if not named:
        return f"{text.rstrip()}\n\n## {name}\n\n{content}\n" if content else text
    heading = headings[named[-1]]
    following = headings[named[-1] + 1].start() if named[-1] + 1 < len(headings) else len(text)
    if not content:
        return text[: heading.start()] + text[following:]
    tail = "\n\n" if following < len(text) else "\n"
    return f"{text[: heading.end()]}\n\n{content}{tail}{text[following:]}"


def _write(path: Path, text: str) -> None:
    # Unique per write, so concurrent writers never share a scratch file; not a `.md` file, so a scan never reads it half written.
    scratch = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    scratch.write_text(text)
    os.replace(scratch, path)


def next_id(root: Path) -> str:
    """`m-N` with N one past the highest on the board, its archived milestones included."""
    highest = -1
    for folder in ("milestones", "archive/milestones"):
        for path in (root / folder).glob("m-*.md"):
            if found := re.match(r"m-(\d+) - ", path.name):
                highest = max(highest, int(found[1]))
    return f"m-{highest + 1}"


def creator(root: Path) -> MilestoneCreator:
    """A board writer that opens a milestone: the next id, `<id> - <title as a slug>.md`, its details as sections."""
    lock = threading.Lock()  # two adds must not both read the same highest id

    def create(title: str, details: Mapping[str, Any], /) -> Written:
        if not title.strip():
            return Written(False, "a milestone needs a title")
        try:
            if unknown := sorted(details.keys() - _DETAILS):
                raise ValueError(f"{unknown[0]} is not a milestone detail")
            sections = {name: _text(field, details[field]) for name, field in _ORDER if field in details}
        except ValueError as refusal:
            return Written(False, str(refusal))
        sections.setdefault("Retro", RETRO_MARKER)
        with lock:
            milestone = next_id(root)
            path = root / "milestones" / f"{milestone} - {_slug(title.strip())}.md"
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                _write(path, _render(milestone, title.strip(), sections))
            except OSError as error:
                return Written(False, f"{path}: {error}")
        return Written(True, milestone)

    return create


def editor(root: Path) -> MilestoneEditor:
    """A board writer that applies every change to a milestone's file in one write, or refuses the whole edit.

    A changed title renames the file to its new slug; the id never changes. Only the named title line and sections are
    rewritten, in place: every other front-matter key, prose and repeated section stays as it was.
    """

    def edit(milestone: str, changes: Mapping[str, Any], /) -> Written:
        if (found := _find(root, milestone)) is None:
            return Written(False, f"{milestone} has no milestone file in {root / 'milestones'}")
        path, frontmatter, _ = found
        try:
            if unknown := sorted(changes.keys() - _DETAILS - {"title"}):
                raise ValueError(f"{unknown[0]} is not an editable field")
            title = str(frontmatter.get("title") or "")
            if "title" in changes:
                if not isinstance(changes["title"], str) or not changes["title"].strip():
                    raise ValueError("title must be text that is not blank")
                title = changes["title"].strip()
            details = {name: _text(field, changes[field]) for name, field in _ORDER if field in changes}
            text = path.read_text().replace("\r\n", "\n")
        except (ValueError, OSError) as refusal:  # raised before any file is written, so a refusal writes nothing
            return Written(False, f"{milestone}: {refusal}")
        target = path.with_name(f"{milestone} - {_slug(title)}.md")
        try:
            text = _with_title(text, title) if "title" in changes else text
            for name, content in details.items():
                text = _with_section(text, name, content)
            _write(target, text)
            if target != path:
                path.unlink()
        except OSError as error:
            return Written(False, f"{path}: {error}")
        return Written(True, f"Updated milestone {milestone}")

    return edit


def archiver(root: Path, holding: Callable[[Collection[str]], list[str] | None]) -> MilestoneArchiver:
    """A board writer that moves a milestone's file to `archive/milestones/` once every task in it is done.

    `holding` answers the open tasks filed under a milestone's id or title, or None while no task can be read: a
    milestone holding one, or whose tasks cannot be read, is refused and stays open.
    """

    def archive(milestone: str, /) -> Written:
        if (found := _find(root, milestone)) is None:
            return Written(False, f"{milestone} has no milestone file in {root / 'milestones'}")
        if (open_tasks := holding({milestone, str(found[1].get("title") or "")})) is None:
            return Written(False, f"{milestone}: the board reads no task history yet, so it cannot tell its tasks are done")
        if open_tasks:
            return Written(
                False, f"{milestone} holds open tasks {', '.join(open_tasks)}: a milestone is archived once every task in it is done"
            )
        target = root / "archive" / "milestones" / found[0].name
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(found[0], target)
        except OSError as error:
            return Written(False, f"{found[0]}: {error}")
        return Written(True, f"Archived milestone {milestone}")

    return archive


def reopener(root: Path) -> Callable[[str], None]:
    """Restores the archived milestone named by id or title, in any case, unless an open one has that name: a task in it
    is open again, and a milestone reads archived only while every task in it is done."""
    restore = restorer(root)

    def reopen(name: str) -> None:
        wanted = name.strip().casefold()

        def named(front: Mapping[str, Any]) -> bool:
            return wanted in {str(front["id"]).strip().casefold(), str(front.get("title") or "").strip().casefold()}

        if not wanted or any(named(front) for _, front, _ in _files(root)):
            return
        for _, front, _ in _files(root, "archive/milestones"):
            if named(front):
                restore(str(front["id"]).strip())

    return reopen


def restorer(root: Path) -> MilestoneRestorer:
    """A board writer that moves an archived milestone's file back to `milestones/`, unchanged."""

    def restore(milestone: str, /) -> Written:
        if (found := _find(root, milestone, "archive/milestones")) is None:
            return Written(False, f"{milestone} has no archived milestone file in {root / 'archive' / 'milestones'}")
        target = root / "milestones" / found[0].name
        if _find(root, milestone) is not None or target.exists():
            return Written(False, f"{milestone} is already open in {root / 'milestones'}")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(found[0], target)
        except OSError as error:
            return Written(False, f"{found[0]}: {error}")
        return Written(True, f"Restored milestone {milestone}")

    return restore
