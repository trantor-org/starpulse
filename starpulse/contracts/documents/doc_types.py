"""The types a document has: a closed set, so the `documents` table holds a CHECK over it and a write names one of them."""

from typing import Literal, get_args

DocType = Literal["specification", "guide", "readme", "postmortem", "other"]

TYPES: tuple[str, ...] = get_args(DocType)
