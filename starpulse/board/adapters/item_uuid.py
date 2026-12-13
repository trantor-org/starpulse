"""The UUID every board item stores beside its key: a v7 minted at create. A Task that existed before a UUID was stored
has the v5 of its board and key, which revision 0074 stamped."""

import uuid


def names(frontmatter: dict) -> set[str]:
    """What names a doc or milestone: its id, its UUID and the ids a rename left in `aliases`."""
    held = frontmatter.get("aliases")
    aliases = map(str, held) if isinstance(held, list) else ()  # a hand-edited scalar names nothing
    return {str(frontmatter["id"]).strip(), str(frontmatter.get("uuid") or ""), *aliases} - {""}


def mint() -> str:
    return str(uuid.uuid7())
