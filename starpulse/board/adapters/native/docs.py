"""Doc records on the native board: Backlog.md's `docs/**/doc-N - slug.<extension>` files, found through the `documents` rows.
Each doc is owned by one task or one milestone, which a create names and which never changes.

A Markdown file holds `id`, `title`, `type`, `created_date` and `updated_date` in its front matter and the doc's text after
it; a file of any other type holds the content alone, and its title and type live in its index row. Folders under `docs/`
(such as `specs/`) are kept: a doc stays in the folder it was filed in until it is moved. The file's name is
`<id> - <title as a slug>.<extension>`, and an archived doc is the same file in `archive/docs/`. An edit rewrites only the front
matter lines and the body it is given, so any other line, and a doc nobody changes, stay byte for byte.
"""

import os
import re
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

import yaml
from sqlalchemy.exc import SQLAlchemyError

from starpulse.board.adapters import item_uuid
from starpulse.board.adapters.native.doc_index import ARCHIVE, DocIndex, Entry
from starpulse.board.model.writes import ONE_SPEC, Written
from starpulse.contracts.documents.doc_links import LISTED, doc_id, doc_link, upcast
from starpulse.contracts.documents.doc_types import TYPES as _TYPES
from starpulse.contracts.documents.doc_types import WRITTEN as _WRITTEN
from starpulse.event_log.schema.tables import uuid_floor
from starpulse.yaml_load import load_yaml

_CREATE = {"type", "folder", "body", "extension", "task", "milestone", "target", "single_spec"}
_EDIT = {"title", "type", "body", "target"}
_FOLDER = re.compile(r"(?!listed(/|$))[\w -]+(/[\w -]+)*")  # `listed/` holds the rows a task's lists keep
_KEPT_BY_LIST = "is kept by its owner's list: change the list"
#: A reference's `target` names one of these, each the column of its row that holds it.
_TARGETS = {"path": "target_path", "url": "target_url", "documentId": "target_document_id"}


def _stamp() -> str:
    """Now, in UTC, as Backlog.md writes a doc's dates."""
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M")


def _parts(text: str) -> tuple[str, str] | None:
    """A doc file's front matter lines and the text after its closing `---` line; None for a file with no front matter."""
    text = text.replace("\r\n", "\n")
    end = text.find("\n---", 4)
    if not text.startswith("---\n") or end == -1 or text[end + 4 : end + 5] not in ("", "\n"):
        return None
    return text[4 : end + 1], text[end + 5 :]


@lru_cache(maxsize=8192)
def _parsed(path: Path, mtime_ns: int, size: int) -> tuple[str, dict, str] | None:
    """A doc file's front matter lines, parsed front matter and body; None for a file that is not a doc.

    Keyed by the file's modification time and size, so a file read twice unchanged is parsed once and a rewrite is read anew.
    """
    try:
        parts = _parts(path.read_text())
    except UnicodeDecodeError:
        return None  # not text, so not a doc
    if parts is None:
        return None
    try:
        frontmatter = load_yaml(parts[0])
    except yaml.YAMLError:
        return None
    return (
        (parts[0], frontmatter, parts[1])
        if isinstance(frontmatter, dict) and str(frontmatter.get("id") or "").strip()
        else None
    )


class _Doc(NamedTuple):
    """A doc's file, its index row, its front matter lines and parsed front matter (a file with none is given its row's), and its body."""

    path: Path
    head: str
    front: dict
    body: str
    entry: Entry


def _stamp_of(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, UTC).strftime("%Y-%m-%d %H:%M")


def _load(root: Path, index: DocIndex, doc: str) -> _Doc | None:
    """The open doc `doc` names, its row found by the index and its file read alone; None when the index has no such row or its file is gone."""
    entry = next((entry for entry in index.holding([doc])[doc] if not entry.path.startswith(ARCHIVE)), None)
    return None if entry is None else _read(root, entry)


def _either(root: Path, index: DocIndex, doc: str) -> tuple[_Doc, bool] | None:
    """The open doc `doc` names, else the archived one, with whether it is archived; a doc's own id wins over another's
    former id."""
    return _first(root, index.holding([doc])[doc])


def _first(root: Path, entries: Iterable[Entry]) -> tuple[_Doc, bool] | None:
    for entry in entries:
        if (found := _read(root, entry)) is not None:
            return found, entry.path.startswith(ARCHIVE)
    return None


def _read(root: Path, entry: Entry) -> _Doc | None:
    """The doc file `entry` indexes, read alone; None when its file is gone.

    A Markdown file's front matter is the record's; any other file has the row's id, title and type, its modification time
    for both dates, and its text as the body (empty for a file that is not text).
    """
    path = root / entry.path
    if entry.path.startswith(LISTED):  # a list's row has no file, and its UUIDv7 says when it was made
        made = _stamp_of((uuid.UUID(entry.uuid).int >> 80) / 1000)
        front = {"id": entry.key, "title": entry.title, "type": entry.type, "created_date": made, "updated_date": made}
        return _Doc(path, "", front, entry.listed_body, entry)
    try:
        stat = path.stat()
        if path.suffix.lower() == ".md":
            if (parsed := _parsed(path, stat.st_mtime_ns, stat.st_size)) is None:
                return None
            head, front, body = parsed
            # Only the row makes a reference, and it holds no retired type, whatever the file says.
            if entry.type == "reference" or front.get("type") not in _WRITTEN:
                front = {**front, "type": entry.type}
            return _Doc(path, head, front, body, entry)
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            text = ""
    except OSError:
        return None  # moved or removed while looking
    when = _stamp_of(stat.st_mtime)
    front = {"id": entry.key, "title": entry.title, "type": entry.type, "created_date": when, "updated_date": when}
    return _Doc(path, "", front, text, entry)


def front(root: Path, index: DocIndex, doc: str) -> dict[str, Any] | None:
    """The front matter of the open doc `doc` (its row's id, title and type for a file that is not Markdown), or None."""
    return found.front if (found := _load(root, index, doc)) else None


def counts(index: DocIndex) -> Counter[str]:
    """The open docs by `type`; a doc with none, or one outside `_TYPES`, counts as `other`."""
    by_type: Counter[str] = Counter()
    for kind, number in index.counts().items():
        by_type[kind if kind in _TYPES else "other"] += number
    return by_type


def _record(
    prefix: str, path: Path, frontmatter: dict, archived: bool = False, entry: Entry | None = None
) -> dict[str, Any]:
    return {
        "id": str(frontmatter["id"]).strip(),
        "uuid": entry.uuid if entry else "",
        "aliases": [str(alias) for alias in frontmatter.get("aliases") or []],
        "title": str(frontmatter.get("title") or ""),
        "type": str(frontmatter.get("type") or ""),
        "created_date": str(frontmatter.get("created_date") or ""),
        "updated_date": str(frontmatter.get("updated_date") or ""),
        "path": str(path).removeprefix(prefix),
        "archived": archived,
        "archived_on": entry.archived_on if entry else None,
        "archive_reason": entry.archive_reason if entry else None,
        "created_by": entry.created_by if entry else "",
        "updated_by": entry.updated_by if entry else "",
        "task": entry.task if entry else None,
        "milestone": entry.milestone if entry else None,
        "target_path": entry.target_path if entry else None,
        "target_url": entry.target_url if entry else None,
        "target_document_id": entry.target_document_id if entry else None,
    }


def linked(field: str, entries: list[str]) -> list[str]:
    """The links a task's list `field` holds, once and as given; ValueError naming `field` for an entry that names a doc,
    which its owner holds and a list never does, or for a command's JSON reply."""
    links = [doc_link(entry) for entry in entries]
    for doc in filter(None, map(doc_id, links)):
        raise ValueError(f"{field} names {doc}: a doc is owned by one task or milestone, so file it with that owner")
    return upcast(links)


def reader(root: Path, index: DocIndex) -> Callable[[Sequence[str]], list[Mapping[str, Any] | None]]:
    """A board reader of the records, each with its body, of the docs a list of ids names in that order, an archived
    doc's included, None for an id naming none; the ids' index rows are read together, each doc file alone."""

    def read(docs: Sequence[str], /) -> list[Mapping[str, Any] | None]:
        held = index.holding(docs)
        records: list[Mapping[str, Any] | None] = []
        for doc in docs:
            if (either := _first(root, held[doc])) is None:
                records.append(None)
                continue
            records.append(_with_body(root, *either))
        return records

    return read


def _with_body(root: Path, found: Any, archived: bool) -> dict[str, Any]:
    prefix = f"{root}/{ARCHIVE if archived else 'docs/'}"
    owner = {"taskId": found.entry.task_id, "milestoneId": found.entry.milestone_id}
    return {**_record(prefix, found.path, found.front, archived, found.entry), **owner, "body": found.body}


def lister(root: Path, index: DocIndex) -> Callable[[str, int, int], tuple[list[Mapping[str, Any]], int]]:
    """A board reader of a page of the docs of one type, an open one before an archived one, bodies left out, and how
    many docs have that type; only the page's index rows and files are read."""

    def listed(kind: str, offset: int, limit: int, /) -> tuple[list[dict[str, Any]], int]:
        entries, total = index.of_type(kind, offset, limit)
        records = []
        for entry in entries:
            if found := _read(root, entry):
                archived = entry.path.startswith(ARCHIVE)
                records.append(
                    _record(
                        f"{root}/{ARCHIVE if archived else 'docs/'}", found.path, found.front, archived, found.entry
                    )
                )
        return records, total

    return listed


def pager(root: Path, index: DocIndex) -> Callable[..., tuple[list[tuple[tuple[int, str], Mapping | None]], int]]:
    """A board reader of the docs `DocIndex.page` names, each at its place with its record and body, None for one whose
    file is gone, and how many the filter keeps; only the page's files are read."""

    def paged(groups, after, limit, /):
        rows, total = index.page(groups, after, limit)
        records: list[tuple[tuple[int, str], Mapping | None]] = []
        for place, entry in rows:
            found = _read(root, entry)
            records.append((place, _with_body(root, found, entry.path.startswith(ARCHIVE)) if found else None))
        return records, total

    return paged


def _slug(title: str) -> str:
    """The file-name slug Backlog.md gives a doc title: `<>:"/\\|?*` read as a space, `'(),` dropped, runs of space as `-`."""
    return re.sub(r"\s+", "-", re.sub(r"['(),]", "", re.sub(r'[<>:"/\\|?*]', " ", title)).strip())


def _line(key: str, value: str) -> str:
    """A front matter line, quoted by YAML only when the value needs it."""
    return yaml.safe_dump({key: value}, allow_unicode=True, width=10**9)


def _set(head: str, key: str, line: str) -> str:
    """`head` with the `key` line (and any lines it continues onto) replaced by `line`, or `line` added at its end."""
    pattern = re.compile(rf"^{key}:.*\n(?:[ \t]+.*\n)*", re.M)
    return pattern.sub(lambda _: line, head, count=1) if pattern.search(head) else head + line


def _body(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("body must be text")
    return value + "\n" if value and not value.endswith("\n") else value


def _kind(value: Any) -> str:
    if value not in _WRITTEN:
        raise ValueError(f"type must be one of {', '.join(_WRITTEN)}")
    return value


def _columns(target: Mapping[str, str] | None) -> dict[str, Any]:
    """The target columns of a row citing `target`, every one None with no target."""
    return {column: (target or {}).get(name) for name, column in _TARGETS.items()}


def _write(path: Path, data: str | bytes, *, new: bool = False) -> None:
    # Unique per write, so concurrent writers never share a scratch file; not a `.md` file, so a scan never reads it half written.
    scratch = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    if isinstance(data, bytes):
        scratch.write_bytes(data)
    else:
        scratch.write_text(data)
    if not new:
        os.replace(scratch, path)
        return
    try:
        os.link(scratch, path)  # FileExistsError rather than replace a file already there
    finally:
        scratch.unlink()


_EXTENSION = re.compile(r"[A-Za-z0-9]{1,8}")
_UNSTORED = (OSError, SQLAlchemyError)


def _rel(root: Path, path: Path) -> str:
    return str(path.relative_to(root))


_NUMBERED = re.compile(r"doc-(\d+) - ")
_SETTLED_NS = 2_000_000_000  # a folder changed within this long may change again inside one timestamp tick


class _Scan(NamedTuple):
    mtime_ns: int
    top: int
    folders: tuple[str, ...]
    names: frozenset[str]
    settled: bool


def _on_disk(root: Path, seen: dict[str, _Scan]) -> int:
    """The highest doc number any file under `docs/` or `archive/docs/` carries, indexed or not. `seen` holds each folder's
    last scan: a folder whose modification time is unchanged and older than `_SETTLED_NS` is not listed again, and one
    that is listed again reads only the names it gained, unless it lost one, which may have been its highest."""
    top, pending, now = 0, [str(root / "docs"), str(root / "archive" / "docs")], time.time_ns()
    while pending:
        folder = pending.pop()
        try:
            mtime = os.stat(folder).st_mtime_ns
        except OSError:
            seen.pop(folder, None)
            continue
        if (scan := seen.get(folder)) is None or not scan.settled or scan.mtime_ns != mtime:
            names, folders = [], []
            with os.scandir(folder) as entries:
                for entry in entries:
                    names.append(entry.name)
                    if entry.is_dir():
                        folders.append(entry.path)
            listed = frozenset(names)
            known = scan.names if scan is not None and scan.names <= listed else frozenset()
            gained = (int(found[1]) for name in listed - known if (found := _NUMBERED.match(name)))
            highest = max((scan.top if known and scan else 0, *gained))
            scan = seen[folder] = _Scan(mtime, highest, tuple(folders), listed, now - mtime >= _SETTLED_NS)
        top = max(top, scan.top)
        pending.extend(scan.folders)
    return top


def _owner(index: DocIndex, details: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The UUIDs of the task and the milestone `details` name, exactly one of them: ValueError for none, both, or an owner
    that does not exist."""
    named = {field: details[field] for field in ("task", "milestone") if details.get(field)}
    if len(named) != 1:
        raise ValueError("a doc needs exactly one owner: a task or a milestone")
    ((field, key),) = named.items()
    if not isinstance(key, str) or (owner := index.uuid_of(key, milestone=field == "milestone")) is None:
        raise ValueError(f"{field} {key} does not exist")
    return (owner, None) if field == "task" else (None, owner)


def creator(root: Path, index: DocIndex) -> Callable[..., Written]:
    """A board writer that files a doc: the next id, `<id> - <title as a slug>.<extension>`, in the folder it names under
    `docs/`, and its index row. A Markdown doc (the default) holds front matter; any other extension holds the body alone.
    With `since`, a doc its owner filed under `request_key` since then is answered instead, or under the title where
    there is no key, as the row's write finds it."""
    lock = threading.Lock()  # two creates must not both read the same highest id
    seen: dict[str, _Scan] = {}

    def create(
        title: str,
        details: Mapping[str, Any],
        /,
        since: float | None = None,
        besides: Collection[str] = (),
        request_key: str | None = None,
    ) -> Written:
        if not title.strip():
            return Written(False, "a doc needs a title")
        try:
            if unknown := sorted(details.keys() - _CREATE):
                raise ValueError(f"{unknown[0]} is not a doc detail")
            folder, extension = details.get("folder", ""), details.get("extension") or "md"
            filed_as_spec = isinstance(folder, str) and folder.split("/")[0] == "specs"
            target = details.get("target")
            kind = details.get("type", "specification" if filed_as_spec else "other")
            kind = kind if target else _kind(kind)  # only a reference cites a target, which makes it one
            body = _body(details.get("body", ""))
            if folder and not (isinstance(folder, str) and _FOLDER.fullmatch(folder)):
                raise ValueError("folder must be a path of plain names under docs/")
            if not (isinstance(extension, str) and _EXTENSION.fullmatch(extension)):
                raise ValueError("extension must be 1 to 8 letters or digits")
            task_id, milestone_id = _owner(index, details)
        except ValueError as refusal:
            return Written(False, str(refusal))

        def filed(taken: int) -> Written:
            """File the doc under the next number past every stored one and `taken`, or answer the one filed again."""
            path = None
            try:
                # the row's write judges the create in its own transaction, so no lock is held around the file for it
                doc, now = f"doc-{max(index.highest(), _on_disk(root, seen), taken) + 1}", _stamp()
                path = root / "docs" / folder / f"{doc} - {_slug(title.strip())}.{extension.lower()}"
                minted = item_uuid.mint()
                names = minted if path.suffix == ".md" else ""  # a file that is not Markdown holds no UUID
                head = (
                    f"id: {doc}\nuuid: {minted}\n{_line('title', title.strip())}type: {kind}\n"
                    f"created_date: '{now}'\nupdated_date: '{now}'\n"
                )
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    _write(path, f"---\n{head}---\n{body}" if path.suffix == ".md" else body, new=True)
                except FileExistsError:  # another process drew the number: its file stays
                    return filed(int(doc.removeprefix("doc-")))
                entry = Entry(_rel(root, path), doc, title.strip(), kind, names, task_id, milestone_id)
                answer = index.put(
                    [entry._replace(**_columns(target))],
                    filed={
                        "since": None if since is None else uuid_floor(since),
                        "besides": sorted(besides),
                        "request_key": request_key,
                    },
                    single_spec=bool(details.get("single_spec")),
                )
            except _UNSTORED as error:
                if path is not None:
                    path.unlink(missing_ok=True)
                return Written(False, f"{path or root}: {error}")
            if answer is None:
                return Written(True, doc)
            path.unlink()
            if answer.get("spec"):
                return Written(False, f"{details['milestone']} already has a specification", rule=ONE_SPEC)
            if held := answer.get("held"):
                return Written(True, held)
            return filed(int(doc.removeprefix("doc-")))

        with lock:
            return filed(0)

    return create


def editor(root: Path, index: DocIndex) -> Callable[[str, Mapping[str, Any]], Written]:
    """A board writer that applies every change to a doc's file and row, or refuses the whole edit.

    A changed title renames the file to its new slug in the same folder; the id never changes. A change that changes
    nothing writes nothing, so `updated_date` moves only when the file does. A doc that is not Markdown has no front
    matter: its title and type live in its row.
    """

    def edit(doc: str, changes: Mapping[str, Any], /) -> Written:
        if (found := _load(root, index, doc)) is None:
            return Written(False, f"{doc} has no doc file in {root / 'docs'}")
        path, head, frontmatter, text, entry = found
        if entry.path.startswith(LISTED):
            return Written(False, f"{doc} {_KEPT_BY_LIST}")
        try:
            if unknown := sorted(changes.keys() - _EDIT):
                raise ValueError(f"{unknown[0]} is not an editable field")
            title, kind, body = str(frontmatter.get("title") or ""), str(frontmatter.get("type") or entry.type), text
            if "title" in changes:
                if not isinstance(changes["title"], str) or not changes["title"].strip():
                    raise ValueError("title must be text that is not blank")
                title = changes["title"].strip()
            if "type" in changes:
                if entry.type == "reference":
                    raise ValueError("a reference keeps its type")
                kind = _kind(changes["type"])
            if "body" in changes:
                body = _body(changes["body"])
            cites = entry._replace(**_columns(changes["target"])) if "target" in changes else entry
        except ValueError as refusal:  # raised before any file is written, so a refusal writes nothing
            return Written(False, f"{doc}: {refusal}")
        was = _record(f"{root / 'docs'}/", path, frontmatter)
        was_kind = was["type"] or entry.type  # a doc with no type in its front matter has its row's
        if (title, kind, body, cites) == (was["title"], was_kind, text, entry):
            return Written(True, f"Updated doc {doc}")
        markdown = path.suffix.lower() == ".md"
        if markdown:
            if title != was["title"]:
                head = _set(head, "title", _line("title", title))
            if kind != was_kind:
                head = _set(head, "type", f"type: {kind}\n")
            head = _set(head, "updated_date", f"updated_date: '{_stamp()}'\n")
        target = path.with_name(f"{entry.key} - {_slug(title)}{path.suffix}")
        renamed = target != path
        try:
            original = None if renamed else path.read_bytes()
            if markdown:
                _write(target, f"---\n{head}---\n{body}")
            elif body != text:
                _write(target, body)
            elif renamed:
                os.link(path, target)  # a title alone leaves the bytes as they are, a file that is not text included
            try:
                index.put([cites._replace(path=_rel(root, target), title=title, type=kind)], replacing=entry.path)
            except _UNSTORED:
                if original is None:
                    target.unlink(missing_ok=True)
                else:
                    _write(path, original)
                raise
            if renamed:
                path.unlink()
        except _UNSTORED as error:
            return Written(False, f"{path}: {error}")
        return Written(True, f"Updated doc {doc}")

    return edit


def archiver(root: Path, index: DocIndex) -> Callable[..., Written]:
    """A board writer that moves a doc's file to `archive/docs/`, under the folder it had in `docs/`, its row with it,
    the `reason` given kept on the row."""

    def archive(doc: str, reason: str | None = None, /) -> Written:
        if (found := _load(root, index, doc)) is None:
            return Written(False, f"{doc} has no doc file in {root / 'docs'}")
        if found.entry.path.startswith(LISTED):
            return Written(False, f"{doc} {_KEPT_BY_LIST}")
        target = root / "archive" / "docs" / found.path.relative_to(root / "docs")
        if refusal := _relink(root, index, found, target, reason):
            return refusal
        return Written(True, f"Archived doc {doc}")

    return archive


def _relink(
    root: Path, index: DocIndex, found: _Doc, target: Path, reason: str | None = None, *, single_spec: bool = False
) -> Written | None:
    """Move the doc's file to `target`, never replacing a file already there, and its row with it; a refusal, else None."""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(found.path, target)
        try:
            moved = found.entry._replace(path=_rel(root, target))
            answer = index.put([moved], replacing=found.entry.path, reason=reason, single_spec=single_spec)
        except _UNSTORED:
            target.unlink()
            raise
        if answer:  # only a second specification is answered rather than written
            target.unlink()
            return Written(False, f"{found.entry.key}: its milestone already has a specification", rule=ONE_SPEC)
        found.path.unlink()
    except FileExistsError:
        return Written(False, f"{found.entry.key}: {target} already exists")
    except _UNSTORED as error:
        return Written(False, f"{found.path}: {error}")
    return None


def restorer(root: Path, index: DocIndex) -> Callable[..., Written]:
    """A board writer that returns an archived doc's file, unchanged, to the folder it names under `docs/`, or, naming
    none, to the one it was archived from."""

    def restore(doc: str, folder: str | None = None, /, *, single_spec: bool = False) -> Written:
        if folder and not (isinstance(folder, str) and _FOLDER.fullmatch(folder)):
            return Written(False, "folder must be a path of plain names under docs/")
        if (either := _either(root, index, doc)) is None:
            return Written(False, f"{doc} has no archived doc file in {root / 'archive' / 'docs'}")
        found, archived = either
        if not archived:
            return Written(False, f"{doc} is already on the board at {found.path}")
        was = found.path.parent.relative_to(root / "archive" / "docs")
        target = root / "docs" / (was if folder is None else folder) / found.path.name
        return _relink(root, index, found, target, single_spec=single_spec) or Written(True, f"Restored doc {doc}")

    return restore


def mover(root: Path, index: DocIndex) -> Callable[[str, str], Written]:
    """A board writer that moves an open doc's file to the folder it names under `docs/`, unchanged, and its row with it."""

    def move(doc: str, folder: str, /) -> Written:
        if folder and not (isinstance(folder, str) and _FOLDER.fullmatch(folder)):
            return Written(False, "folder must be a path of plain names under docs/")
        if (found := _load(root, index, doc)) is None:
            return Written(False, f"{doc} has no doc file in {root / 'docs'}")
        if found.entry.path.startswith(LISTED):
            return Written(False, f"{doc} {_KEPT_BY_LIST}")
        target = root / "docs" / folder / found.path.name
        if target == found.path:
            return Written(True, f"Moved doc {doc}")
        return _relink(root, index, found, target) or Written(True, f"Moved doc {doc}")

    return move
