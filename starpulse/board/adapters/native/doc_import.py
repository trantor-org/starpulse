"""List where the doc files a board holds and its `documents` rows disagree, and remove the files no row owns.

A doc file is `doc-<N> - <title>.<extension>` under `docs/` or `archive/docs/`, of any type: a Markdown file counts when
its front matter names an `id`, so a README or an attachment is no doc. A row exists only with an owner, which a create
names, so a file found on disk is never given one: `check` lists it, and `remove` deletes it.
"""

import os
import re
from pathlib import Path

from starpulse.board.adapters.native import docs as native_docs
from starpulse.board.adapters.native.doc_index import DocIndex
from starpulse.contracts.documents.doc_links import LISTED

_DOC = re.compile(r"(doc-\d+) - (.+)\.([A-Za-z0-9]+)")


def _is_doc(path: str, name: str, stat: os.stat_result) -> bool:
    if (found := _DOC.fullmatch(name)) is None or found[3] == "tmp":  # a `.tmp` file is a write in flight
        return False
    if found[3].lower() != "md":
        return True
    try:
        return native_docs._parsed(Path(path), stat.st_mtime_ns, stat.st_size) is not None
    except OSError:
        return False  # moved or removed while looking


def _found(root: Path) -> set[str]:
    """Each doc file under `docs/` and `archive/docs/`, as its path relative to `root`."""
    found: set[str] = set()
    pending = [str(root / "docs"), str(root / "archive" / "docs")]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for item in entries:
                    if item.is_dir(follow_symlinks=False):
                        pending.append(item.path)
                    elif _is_doc(item.path, item.name, item.stat()):
                        found.add(os.path.relpath(item.path, root))
        except OSError:
            continue  # absent, or moved or removed while looking
    return found


def check(root: Path, index: DocIndex) -> tuple[list[str], list[str]]:
    """The doc files with no row and the rows with no file, as paths relative to `root`, each sorted."""
    found, held = _found(root), {entry.path for entry in index.entries() if not entry.path.startswith(LISTED)}
    return sorted(found - held), sorted(held - found)


def remove(root: Path, paths: list[str]) -> None:
    """Delete the doc files at `paths`, relative to `root`; one already gone is left."""
    for path in paths:
        (root / path).unlink(missing_ok=True)
