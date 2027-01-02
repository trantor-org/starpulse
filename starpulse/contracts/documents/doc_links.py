"""What one entry of a task's `documentation` list may be. It imports no model library, so the board's own writer
holds an internal caller to the rule the request models hold an HTTP client to.

An entry naming a board doc is stored as its id, so it survives the doc's move; one written before that held the doc's
file path, which `upcast` reads as the id without rewriting the History that holds it."""

import re
from collections.abc import Iterable
from pathlib import PurePosixPath

_DOC_ID = re.compile(r"(doc-\d+)(?!\S)")
_BOARD_DOC = re.compile(r"(?:^|/)board/(?:archive/)?docs/(?:[^/]+/)?(doc-\d+)(?: - [^/]*|\.[^/]*)?$")

#: The folder of the `documents` rows a task's or milestone's list keeps, which have no file.
LISTED = "docs/listed/"
#: One entry as a JSON schema pattern: text that opens no JSON object or array.
PATTERN = r"^\s*([^\s\[{]|$)"


def doc_link(entry: str) -> str:
    """`entry` stripped, or ValueError when it is a JSON object or array: a command's reply passed for its doc id."""
    if (link := entry.strip()).startswith(("{", "[")):
        raise ValueError(f"documentation entry {link!r} is a JSON reply, not a link; pass its doc id (doc-N) instead")
    return link


def doc_id(entry: str) -> str:
    """The id of the board doc `entry` names, empty for any other link: a bare id, a `doc-N — path` bullet, or a path
    to the doc's file in the board's `docs` or `archive/docs` folder, whose name opens with its id."""
    link = entry.strip()
    if "doc-" not in link:  # neither pattern can match, and building the path cost a third of a milestone list's CPU
        return ""
    found = _DOC_ID.match(link) or _BOARD_DOC.search(str(PurePosixPath(link)))
    return found.group(1) if found else ""


def upcast(entries: Iterable[str]) -> list[str]:
    """`entries` with each naming a board doc read as its id, keeping one link per doc and every other link as stored."""
    return list(dict.fromkeys(doc_id(entry) or entry for entry in entries))
