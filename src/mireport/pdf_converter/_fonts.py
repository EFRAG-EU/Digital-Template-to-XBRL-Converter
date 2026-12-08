"""Stand-in fonts for a PDF whose own pdf2htmlEX could not rebuild.

pdf2htmlEX embeds each of the PDF's fonts as ``@font-face`` ``ffN`` and draws
text with ``.ffN{font-family:ffN;...;font-style:normal;font-weight:normal}``:
weight and slant live in the glyphs. When a font can't be rebuilt, the text is
right but its glyphs are wrong, so every embedded font is dropped (the message
doesn't say which one failed). Each still carries the PDF font's own name, so
:func:`standInFonts` keeps what can be kept: that family by name, for readers
who have it, then the generic family it belongs to, bold and italic as the name
says.
"""

from __future__ import annotations

import base64
import binascii
import io
import re
from typing import TYPE_CHECKING, NamedTuple

import tinycss2
from PIL import ImageFont
from tinycss2.ast import (
    AtRule,
    Declaration,
    FunctionBlock,
    IdentToken,
    ParseError,
    QualifiedRule,
    StringToken,
    URLToken,
)
from tinycss2.serializer import serialize_string_value

if TYPE_CHECKING:
    from collections.abc import Sequence

    from tinycss2.ast import Node

_MONOSPACE = re.compile(
    r"mono|courier|consol|menlo|typewriter|inconsolata", re.IGNORECASE
)
_SERIF = re.compile(
    r"serif|times|georgia|garamond|cambria|palatino|antiqua|baskerville|bodoni"
    r"|century|minion|caslon|didot",
    re.IGNORECASE,
)
# At-rules holding rules, as @media does; the rest (@page, @keyframes) are left alone.
_GROUPS = frozenset({"media", "supports"})
_BOLD = re.compile(r"bold|black|heavy", re.IGNORECASE)
_ITALIC = re.compile(r"italic|oblique", re.IGNORECASE)


class StandIn(NamedTuple):
    """What a font's text is shown in instead: CSS values."""

    family: str
    weight: str
    style: str


def standInFor(family: str, style: str) -> StandIn:
    """The stand-in for a font named @family, in style @style (as a font's name
    table gives them; empty when unknown)."""
    if _MONOSPACE.search(family):
        generic = "monospace"
    elif _SERIF.search(family) and "sans" not in family.lower():
        generic = "serif"
    else:
        generic = "sans-serif"
    named = f'"{serialize_string_value(family)}",{generic}' if family else generic
    both = f"{family} {style}"
    return StandIn(
        named,
        "bold" if _BOLD.search(both) else "normal",
        "italic" if _ITALIC.search(both) else "normal",
    )


def fontName(data: bytes) -> tuple[str, str]:
    """The family and style named in font @data; empty when it can't be read."""
    try:
        family, style = ImageFont.truetype(io.BytesIO(data), 10).getname()
    except (OSError, ValueError):
        return "", ""
    return family or "", style or ""


def standInFonts(cssTexts: Sequence[str]) -> list[str]:
    """Drop every ``@font-face`` in @cssTexts, and show each ``font-family``
    naming one in its stand-in instead. Only unquoted names, in ``font-family``,
    are followed, as pdf2htmlEX writes them."""
    sheets = [
        tinycss2.parse_stylesheet(text, skip_comments=False, skip_whitespace=False)
        for text in cssTexts
    ]
    standIns: dict[str, StandIn] = {}
    for rules in sheets:
        for rule in rules:
            if _isFontFace(rule):
                declared = _declarations(rule)
                if names := _idents(declared.get("font-family")):
                    standIns[names[0]] = standInFor(
                        *fontName(_dataOf(declared.get("src")))
                    )
    if not standIns:
        return list(cssTexts)
    for rules in sheets:
        rules[:] = [rule for rule in rules if not _isFontFace(rule)]
        _useStandIns(rules, standIns)
    return [tinycss2.serialize(rules) for rules in sheets]


def _useStandIns(rules: list[Node], standIns: dict[str, StandIn]) -> None:
    for rule in rules:
        if isinstance(rule, AtRule) and rule.lower_at_keyword in _GROUPS:
            nested = tinycss2.parse_rule_list(rule.content or [])
            if any(isinstance(n, ParseError) for n in nested):
                continue
            _useStandIns(nested, standIns)
            rule.content = tinycss2.parse_component_value_list(
                tinycss2.serialize(nested)
            )
        elif isinstance(rule, QualifiedRule):
            declared = _declarations(rule)
            names = _idents(declared.get("font-family"))
            if len(names) == 1 and (standIn := standIns.get(names[0])):
                values = {
                    **{name: d.serialize() for name, d in declared.items()},
                    "font-family": f"font-family:{standIn.family}",
                    "font-style": f"font-style:{standIn.style}",
                    "font-weight": f"font-weight:{standIn.weight}",
                }
                rule.content = tinycss2.parse_component_value_list(
                    "".join(f"{value};" for value in values.values())
                )


def _isFontFace(rule: Node) -> bool:
    return isinstance(rule, AtRule) and rule.lower_at_keyword == "font-face"


def _declarations(rule: AtRule | QualifiedRule) -> dict[str, Declaration]:
    """@rule's declarations by name, in order; the last of each name wins."""
    return {
        d.lower_name: d
        for d in tinycss2.parse_declaration_list(
            rule.content or [], skip_comments=True, skip_whitespace=True
        )
        if isinstance(d, Declaration)
    }


def _idents(declaration: Declaration | None) -> list[str]:
    if declaration is None:
        return []
    return [t.value for t in declaration.value if isinstance(t, IdentToken)]


def _dataOf(src: Declaration | None) -> bytes:
    """The font in the first ``data:`` URL of @src, or nothing."""
    for token in src.value if src is not None else []:
        if isinstance(token, URLToken):
            url = token.value
        elif isinstance(token, FunctionBlock) and token.lower_name == "url":
            url = next(
                (a.value for a in token.arguments if isinstance(a, StringToken)), ""
            )
        else:
            continue
        head, _, data = url.partition(",")
        if head.startswith("data:") and head.endswith(";base64"):
            try:
                return base64.b64decode(data)
            except binascii.Error:
                return b""
    return b""
