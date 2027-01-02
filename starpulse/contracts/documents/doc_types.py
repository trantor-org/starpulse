"""The types a document has: a closed set, so the `documents` table holds a CHECK over it and a write names one of them."""

from typing import Literal, get_args

DocType = Literal["specification", "reference", "postmortem", "other"]

TYPES: tuple[str, ...] = get_args(DocType)

#: The types a create or an edit of a doc names: a reference is filed with its target, which neither takes.
WRITTEN: tuple[str, ...] = tuple(kind for kind in TYPES if kind != "reference")
