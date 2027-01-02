"""Matching a Markdown value against the owner's example Markdown. Headings match by level and title in any order, and a
list, table, code block or quote under a template heading asks for one of that type under it. Words are never compared."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from markdown_it import MarkdownIt
from markdown_it.token import Token

_PARSER = MarkdownIt("commonmark").enable("table")
#: An HTML comment, `<!-->` and `<!--->` included.
_COMMENT = re.compile(r"<!--(?:-?>|.*?-->)", re.DOTALL)
#: The block types a template asks for by holding one, in the order a fault lists them.
_ASKED = ("list", "table", "code block", "quote")
_BLOCKS = {
    "bullet_list_open": "list",
    "ordered_list_open": "list",
    "table_open": "table",
    "fence": "code block",
    "code_block": "code block",
    "blockquote_open": "quote",
}


@dataclass
class _Section:
    """What lies between one heading and the next, of any level; level 0 is what comes before the first heading."""

    level: int = 0
    title: str = ""
    blocks: set[str] = field(default_factory=set)
    written: bool = False
    """Holds anything but HTML comments and rules."""

    @property
    def heading(self) -> str:
        return f"{'#' * self.level} {self.title}"


def _comment(token: Token) -> bool:
    """Whether the block is HTML comments alone."""
    return token.type == "html_block" and not _COMMENT.sub("", token.content).strip()


def _sections(text: str) -> list[_Section]:
    """The sections of `text` in order. A heading inside a list or quote is content, and one inside code is code."""
    sections = [_Section()]
    tokens = iter(_PARSER.parse(text))
    for token in tokens:
        if token.type == "heading_open" and token.level == 0:
            title = _COMMENT.sub("", next(tokens).content)
            sections.append(_Section(int(token.tag[1:]), " ".join(title.split())))
        elif (token.block and token.nesting >= 0 and token.type not in ("inline", "hr")) and not _comment(token):
            sections[-1].written = True
            if block := _BLOCKS.get(token.type):
                sections[-1].blocks.add(block)
    return sections


def _merged(sections: Iterable[_Section]) -> _Section:
    merged = _Section()
    for section in sections:
        merged.blocks |= section.blocks
        merged.written = merged.written or section.written
    return merged


def _under(sections: list[_Section], level: int, title: str) -> _Section | None:
    """What lies under every heading of `level` and `title`, its subsections included; None without such a heading."""
    found: list[_Section] = []
    inside = False
    for section in sections:
        if section.level <= level:
            inside = (section.level, section.title) == (level, title)
        if inside:
            found.append(section)
    return _merged(found) if found else None


def asks_for_structure(template: str) -> bool:
    """Whether a value can fail `template`: it holds a heading or a block."""
    sections = _sections(template)
    return len(sections) > 1 or sections[0].written


def markdown_faults(template: str, value: str) -> list[str]:
    """Each part of `template` that `value` lacks, such as `## Scope: missing list`."""
    asked, held = _sections(template), _sections(value)
    faults: list[str] = []
    for section in asked:
        if section.level:
            where, found = f"{section.heading}: ", _under(held, section.level, section.title)
            if found is None:
                faults.append(f"{where}missing section")
                continue
        elif len(asked) > 1:
            where, found = "before the first heading: ", held[0]
        else:
            where, found = "", _merged(held)
        missing = [f"{where}missing {block}" for block in _ASKED if block in section.blocks - found.blocks]
        if section.written and not found.written and not missing:
            missing = [f"{where}empty section" if section.level else f"{where}empty"]
        faults.extend(missing)
    return list(dict.fromkeys(faults))
