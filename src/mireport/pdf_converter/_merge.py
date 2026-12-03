"""Merging a converted, normalised PDF into another Inline XBRL document.

An alternative to document set membership (:mod:`._convert`,
:mod:`mireport.report.reportpackage`): rather than travel as its own document
next to the tagged report, a merged annex becomes a subtree of the report's own
document — appended to the back, one per uploaded PDF, each with its own table
of contents entry.

Two things a standalone document set member gets for free break once several
documents become one: id uniqueness (an `id` is a document-wide XML constraint,
not something the merge can scope away) and CSS isolation (a stylesheet that
was written assuming it owns the whole page now shares a cascade with the
report's own). Both are handled here, once per annex, so that:

- every id the annex defines, and every same-document reference to one
  (``href="#..."``, ``for``, ``aria-describedby`` and friends), is renamed
  unique to this annex (:func:`_renameIds`);
- the annex's own CSS can never affect anything outside its container, via
  ``@scope`` (:func:`_wrapCss`), and its ``@font-face`` names, which
  ``@scope`` doesn't confine, are renamed unique to it
  (:func:`replaceFontFamilies`).

A third is that pdf2htmlEX wraps its pages in a viewer built to fill the
browser window, which in a merged report covers the report itself; only the
pages are kept (:func:`_dropViewer`).

Isolation the other way round — keeping the *report's* own CSS from reaching
into a merged annex — is handled here too, rather than by touching the
report's stylesheet at all: an unlayered, id-prefixed reset is emitted ahead of
the annex's ``@scope``-wrapped rules in the same ``<style>``. This deliberately
does not use a ``@layer`` for the annex CSS: unlayered author declarations
always beat *every* layered declaration regardless of specificity, so putting
the annex's own rules in a layer would have made the report's unlayered rules
win inside the annex — backwards from what is wanted. An unlayered, id-prefixed
reset instead outranks the report's `body.theme-dark a:link`-style rules on
specificity alone, and (being unlayered, same as everything else here) simply
comes later in source order than the report's own ``<style>``.

Known gap: nested rules (``@media``, ``@supports``) are not descended into when
renaming id selectors, and ``@keyframes`` names are not renamed between
annexes. pdf2htmlEX's keyframes are the same in every document, and neither
converter puts an id selector in a nested rule; if one starts to,
:func:`_renameIdSelectors` is the place to extend.

:func:`mergeAnnexesIntoReport` is the other half of this module: it takes the
finished, already-tagged report (the output of
:meth:`mireport.report.inlinereport.InlineReport.getInlineReport`) and splices
one or more :class:`MergedAnnex` into it, entirely with lxml, after the fact.
The report generator itself carries no knowledge that supplementary PDFs
exist — nothing here reaches back into ``inlinereport.py`` or its templates.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, NamedTuple

import tinycss2
from lxml import etree
from tinycss2.ast import (
    AtRule,
    CurlyBracketsBlock,
    Declaration,
    DimensionToken,
    HashToken,
    IdentToken,
    LiteralToken,
    QualifiedRule,
)

from mireport.filesupport import FilelikeAndFileName
from mireport.html_to_xhtml import XHTML_NAMESPACE
from mireport.pdf_converter._exceptions import PdfConversionError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from tinycss2.ast import Node


# The class of a merged annex's container, and (through ANNEX_LABELS) of the
# wrapper normalisation puts round a document set member's body: one name, so
# an annex is recognisable (and, e.g., selectable by a future print stylesheet)
# whichever code wrapped it.
ANNEX_CLASS = "pdf-annex"

# Added to a pdf2htmlEX page wider than it is tall, so it prints landscape.
LANDSCAPE_CLASS = "pdf-annex-landscape"

# Attributes whose value (or, for the first, only when it starts with "#") is
# a same-document id reference that must follow an id it points to when that
# id is renamed. Not exhaustive of every ARIA attribute, but every one a PDF
# converter has a reason to emit (page anchors, exactly what pdftohtml links
# between pages with).
_ID_REF_ATTRIBUTES = (
    "for",
    "aria-describedby",
    "aria-labelledby",
    "aria-owns",
    "aria-controls",
    "aria-activedescendant",
)


# The XHTML Strict elements an HTML parser knows have no end tag, and so the
# only ones it reads correctly when self-closed.
_VOID_ELEMENTS = frozenset(
    {"area", "base", "br", "col", "hr", "img", "input", "link", "meta", "param"}
)


def _tag(localName: str, namespace: str = XHTML_NAMESPACE) -> str:
    return f"{{{namespace}}}{localName}"


class MergedAnnex(NamedTuple):
    """One converted PDF, ready to be spliced into another report's HTML.

    :param anchor_id: unique id of the wrapping container, used both as the
        CSS ``@scope`` root and as the in-document anchor a table of contents
        entry links to.
    :param label: the original PDF's filename, for display in that entry.
    :param body: the annex's content as one XHTML ``div`` carrying
        @anchor_id as its id. :func:`mergeAnnexesIntoReport` appends a copy,
        so an annex is never changed by merging it.
    :param head_css: the annex's own CSS, scoped to @anchor_id with ``@scope``
        and preceded by an unlayered reset that keeps the report's own styling
        from reaching inside, ready to be inserted as-is inside a ``<style>``
        element in the merged document's ``<head>``.
    """

    anchor_id: str
    label: str
    body: etree._Element
    head_css: str


def buildMergedAnnex(root: etree._Element, *, index: int, label: str) -> MergedAnnex:
    """Turn one PDF's normalised XHTML into a :class:`MergedAnnex`. @root's
    body content moves into the annex, so @root is used up.

    @root must already be valid XHTML with no ``ix:header`` — i.e. the output
    of :func:`mireport.pdf_converter.convertPdfToXhtml` called with
    ``injectIxHeader=False``. A merged document needs exactly one header,
    supplied by the report the annex joins, not one per source PDF.

    :param index: distinguishes this annex from any others being merged into
        the same report. Used to derive @anchor_id (``pdf-annex-{index}``) and
        the CSS layer name, so that several annexes' ids and layers cannot
        collide with each other.
    """
    anchorId = f"pdf-annex-{index}"
    _dropViewer(root)
    idMap = _renameIds(root, prefix=f"{anchorId}-")
    cssTexts = _extractStyles(root)
    _markLandscapePages(root, cssTexts)
    headCss = _wrapCss(cssTexts, anchorId=anchorId, idMap=idMap)
    body = _extractBody(root, anchorId=anchorId)
    return MergedAnnex(anchor_id=anchorId, label=label, body=body, head_css=headCss)


def _dropViewer(root: etree._Element) -> None:
    """Take the pages in @root out of pdf2htmlEX's document viewer.

    Its stock template puts the pages in ``#page-container``, a scroller
    absolutely positioned to fill the browser window, beside an outline
    ``#sidebar`` and a loading indicator. Merged into a report, that container
    is positioned against the report's top-left corner and draws over it. So
    the pages take the container's place and the rest goes. The viewer's CSS
    rules stay but match nothing. pdftohtml's output has none of these.
    """
    for element in root.xpath(
        "//*[@id='sidebar' or contains(concat(' ', @class, ' '), ' loading-indicator ')]"
    ):
        del element[:]
        element.text = None
        _replaceWithChildren(element)
    for element in root.xpath("//*[@id='page-container']"):
        _replaceWithChildren(element)


def _replaceWithChildren(element: etree._Element) -> None:
    """Put @element's content where @element is, text and tail included."""
    parent = element.getparent()
    assert parent is not None
    children = list(element)
    # Text with no element of its own joins whatever comes before it.
    before = element.text or ""
    if children:
        children[-1].tail = (children[-1].tail or "") + (element.tail or "") or None
    else:
        before += element.tail or ""
    if before:
        if (previous := element.getprevious()) is not None:
            previous.tail = (previous.tail or "") + before
        else:
            parent.text = (parent.text or "") + before
    index = parent.index(element)
    parent[index : index + 1] = children


def _renameIds(root: etree._Element, *, prefix: str) -> dict[str, str]:
    """Rename every ``id`` in @root to ``{prefix}{original id}``, rewriting
    same-document references (``href="#..."`` and :data:`_ID_REF_ATTRIBUTES`)
    to match. Returns the old-to-new mapping, for :func:`_wrapCss` to apply the
    same renaming to any ``#id`` CSS selector.
    """
    idMap: dict[str, str] = {}
    for element in root.iter():
        if not isinstance(element.tag, str):
            continue
        oldId = element.get("id")
        if oldId is not None and oldId not in idMap:
            idMap[oldId] = f"{prefix}{oldId}"
    if not idMap:
        return idMap

    for element in root.iter():
        if not isinstance(element.tag, str):
            continue
        if (oldId := element.get("id")) is not None:
            element.set("id", idMap[oldId])
        if (
            (href := element.get("href")) is not None
            and href.startswith("#")
            and (renamed := idMap.get(href[1:])) is not None
        ):
            element.set("href", f"#{renamed}")
        for attribute in _ID_REF_ATTRIBUTES:
            if (value := element.get(attribute)) is None:
                continue
            rewritten = " ".join(idMap.get(token, token) for token in value.split())
            if rewritten != value:
                element.set(attribute, rewritten)
    return idMap


def _extractStyles(root: etree._Element) -> list[str]:
    """Detach and return the text of every ``<style>`` in @root's ``<head>``.

    They belong scoped and layered in :func:`_wrapCss`'s output, not verbatim
    in the merged document's head, so they are removed here rather than left
    for the caller to skip over.
    """
    head = root.find(_tag("head"))
    if head is None:
        return []
    texts = []
    for style in list(head.findall(_tag("style"))):
        if style.text:
            texts.append(style.text)
        head.remove(style)
    return texts


def _renameIdSelectors(cssText: str, idMap: dict[str, str]) -> str:
    """Rewrite any ``#id`` selector in @cssText to the id it was renamed to.

    Declaration values (e.g. ``color: #fff``) are untouched: a ``HashToken``
    only means an id selector when it appears in a rule's prelude, not its
    declaration block. Nested rules (``@media``, ``@supports``) are not
    descended into — see the module docstring.
    """
    if not idMap:
        return cssText
    rules = tinycss2.parse_stylesheet(
        cssText, skip_comments=False, skip_whitespace=False
    )
    changed = False
    for rule in rules:
        if not isinstance(rule, QualifiedRule):
            continue
        for token in rule.prelude:
            if isinstance(token, HashToken) and token.value in idMap:
                token.value = idMap[token.value]
                changed = True
    return tinycss2.serialize(rules) if changed else cssText


def _markLandscapePages(root: etree._Element, cssTexts: Sequence[str]) -> None:
    """Add :data:`LANDSCAPE_CLASS` to each pdf2htmlEX page (``.pf``) in @root
    wider than it is tall, to print on landscape paper. A page's size is in
    its ``wN`` and ``hN`` classes (:func:`_pageSizeClasses`)."""
    sizeClasses = _pageSizeClasses(cssTexts)
    for page in root.xpath("//*[contains(concat(' ', @class, ' '), ' pf ')]"):
        classes = page.get("class", "").split()
        size = dict(sizeClasses[c] for c in classes if c in sizeClasses)
        if size.get("width", 0) > size.get("height", 0):
            page.set("class", " ".join([*classes, LANDSCAPE_CLASS]))


def _pageSizeClasses(cssTexts: Sequence[str]) -> dict[str, tuple[str, float]]:
    """pdf2htmlEX's page width and height classes, e.g.
    ``.w0{width:793.919802px;}``: each class name, with the property it sets
    and its size in pixels. Only top-level (screen) rules are read; pdf2htmlEX
    gives the same sizes again in pt inside ``@media print``."""
    sizeClasses: dict[str, tuple[str, float]] = {}
    for text in cssTexts:
        for rule in tinycss2.parse_stylesheet(text, skip_whitespace=True):
            if not isinstance(rule, QualifiedRule):
                continue
            declarations = tinycss2.parse_declaration_list(
                rule.content, skip_comments=True, skip_whitespace=True
            )
            match _significant(rule.prelude), declarations:
                case (
                    [LiteralToken(value="."), IdentToken(value=name)],
                    [Declaration(lower_name="width" | "height" as dimension) as size],
                ):
                    match _significant(size.value):
                        case [DimensionToken(lower_unit="px", value=pixels)]:
                            sizeClasses.setdefault(name, (dimension, pixels))
    return sizeClasses


def _significant(tokens: Sequence[Node]) -> list[Node]:
    """@tokens without whitespace and comments."""
    return [t for t in tokens if t.type not in ("whitespace", "comment")]


def replaceFontFamilies(
    cssTexts: Sequence[str],
    replacement: Callable[[str], str],
    *,
    keepFontFaces: bool = True,
) -> list[str]:
    """Replace every font family an ``@font-face`` in @cssTexts defines, there
    and in every ``font-family``/``font`` naming it, with ``replacement(name)``.
    Without @keepFontFaces, the ``@font-face`` rules are dropped. Only unquoted
    names are replaced, as pdf2htmlEX writes them.
    """
    sheets = [
        tinycss2.parse_stylesheet(text, skip_comments=False, skip_whitespace=False)
        for text in cssTexts
    ]
    names = {
        token.value
        for rules in sheets
        for rule in rules
        if _isFontFace(rule)
        for token in _fontFamilyTokens(rule.content or [])
    }
    if not names:
        return list(cssTexts)
    if not keepFontFaces:
        sheets = [[rule for rule in rules if not _isFontFace(rule)] for rules in sheets]
    for rules in sheets:
        for rule in rules:
            if isinstance(rule, (AtRule, QualifiedRule)):
                for token in _fontFamilyTokens(rule.content or []):
                    if token.value in names:
                        token.value = replacement(token.value)
    return [tinycss2.serialize(rules) for rules in sheets]


def _isFontFace(rule: Node) -> bool:
    return isinstance(rule, AtRule) and rule.lower_at_keyword == "font-face"


def _fontFamilyTokens(tokens: list[Node]) -> Iterator[IdentToken]:
    """The identifiers in each ``font-family`` and ``font`` declaration in
    @tokens, rules nested in blocks (``@media``) included."""
    declared: str | None = None
    inValue = False
    for token in tokens:
        if token.type in ("whitespace", "comment"):
            continue
        if isinstance(token, CurlyBracketsBlock):
            yield from _fontFamilyTokens(token.content)
            declared, inValue = None, False
        elif token == ":" and declared in ("font-family", "font"):
            inValue = True
        elif token == ";":
            declared, inValue = None, False
        elif inValue and isinstance(token, IdentToken):
            yield token
        else:
            declared = token.lower_value if isinstance(token, IdentToken) else None


def _wrapCss(cssTexts: Sequence[str], *, anchorId: str, idMap: dict[str, str]) -> str:
    """Combine @cssTexts into one stylesheet, isolated to @anchorId.

    Isolation is two-directional but asymmetric in mechanism. Annex CSS is
    kept from reaching outside @anchorId's subtree with ``@scope``. The
    report's own CSS is kept from reaching in with an unlayered, id-prefixed
    reset placed *before* the scoped rules: ``#{anchorId} { all: revert; }``
    stops the report's typography inheriting past the wrapper, and an
    id-prefixed reset on every link state stops the report's ``a:link`` /
    ``a:hover`` / ``a:visited`` rules (including its dark-theme variants)
    matching inside — those are the only report rules with any real chance of
    matching annex markup at all, since everything else the report defines is
    scoped to classes (``.page``, ``.fact``, ``.toc-*``, ...) an annex never
    has. See the module docstring for why this is not a ``@layer``.

    Last, pdf2htmlEX's pages (``.pf``) are spaced and shadowed on screen like
    the report's own ``.page``, rather than in pdf2htmlEX's darker style, and
    printed on A4 like them, one page to a sheet. pdf2htmlEX's print CSS gives
    sizes in points but with its numbers for pixels at real size, 4/3 too big,
    so ``zoom`` scales the pages back.
    """
    # A font face is not confined by @scope, and pdf2htmlEX names its fonts
    # ff1, ff2, ... in every document, so unrenamed, the last annex's fonts
    # would draw every annex's text, with the wrong glyphs.
    fontsRenamed = replaceFontFamilies(cssTexts, lambda name: f"{anchorId}-{name}")
    body = "\n".join(
        _renameIdSelectors(text, idMap) for text in fontsRenamed if text.strip()
    )
    reset = (
        f"#{anchorId} {{ all: revert; }}\n"
        f"#{anchorId} a, #{anchorId} a:link, #{anchorId} a:visited, "
        f"#{anchorId} a:hover {{ all: revert; }}\n"
    )
    pages = (
        "@media screen {\n"
        f"#{anchorId} .pf {{ margin: 10mm auto; box-shadow: 0 0 5px rgba(0, 0, 0, 0.1); }}\n"
        f"body.theme-dark #{anchorId} .pf {{ box-shadow: 0 0 8px rgba(0, 0, 0, 0.4); }}\n"
        "}\n"
        "@media print {\n"
        f"#{anchorId} .pf {{ zoom: 0.75; page: pdf-annex-portrait; }}\n"
        f"#{anchorId} .pf.{LANDSCAPE_CLASS} {{ page: pdf-annex-landscape; }}\n"
        "}\n"
        "@page pdf-annex-portrait { size: A4 portrait; margin: 0; }\n"
        "@page pdf-annex-landscape { size: A4 landscape; margin: 0; }\n"
    )
    return f"{reset}@scope (#{anchorId}) {{\n{body}\n}}\n{pages}"


def _extractBody(root: etree._Element, *, anchorId: str) -> etree._Element:
    """Move @root's ``<body>`` content into one wrapping ``div``."""
    wrapper = etree.Element(
        _tag("div"),
        {"id": anchorId, "class": ANNEX_CLASS},
        nsmap={None: XHTML_NAMESPACE},
    )
    if (body := root.find(_tag("body"))) is not None:
        wrapper.text = body.text
        for child in list(body):
            wrapper.append(child)
    etree.cleanup_namespaces(wrapper)
    return wrapper


def _keepEmptyElementsOpen(root: etree._Element) -> None:
    """Give every empty, non-void XHTML element in @root empty text, so that
    lxml writes ``<div></div>`` rather than ``<div/>``.

    The merged report is an ``.html`` file with an HTML doctype, so a browser
    opening it parses it as HTML, where ``<div/>`` is only a start tag: every
    sibling after it ends up inside it. pdf2htmlEX ends each page with an empty
    ``<div class="pi">``, so each page would be nested inside the one before
    it.
    """
    for element in root.iter(f"{{{XHTML_NAMESPACE}}}*"):
        if (
            element.text is None
            and len(element) == 0
            and etree.QName(element).localname not in _VOID_ELEMENTS
        ):
            element.text = ""


def mergeAnnexesIntoReport(
    report: FilelikeAndFileName,
    annexes: Sequence[MergedAnnex],
    *,
    tocLabel: str = "Annexes",
) -> FilelikeAndFileName:
    """Splice @annexes into the back of @report.

    @report is the finished output of
    :meth:`mireport.report.inlinereport.InlineReport.getInlineReport` — this
    works entirely on its already-tagged bytes, reparsed with lxml, so that
    the report generator itself never needs to know supplementary PDFs exist.
    For each annex, in order: its ``<style>`` (:attr:`MergedAnnex.head_css`,
    already isolated both ways — see :func:`_wrapCss`) is appended to
    ``<head>``; its content (:attr:`MergedAnnex.body`) is appended to
    ``<body>``; and one entry linking to it is appended to the report's own
    table of contents, grouped under @tocLabel exactly like every other
    heading group there (see
    ``inline-report-presentation.html.jinja``'s table-of-contents markup) —
    except @tocLabel is a hardcoded English string, since there is no
    taxonomy-derived label to draw one from for annex content.

    Returns @report unchanged if @annexes is empty, rather than round-tripping
    it through lxml for nothing: that round-trip is not byte-identical to the
    original (lxml collapses the newline-indented ``xmlns:`` declarations on
    the ``<html>`` start tag onto one line, and reorders them ahead of other
    attributes). Arelle validates the result fine either way, but there is no
    reason to pay for, or risk, a cosmetic difference when there is nothing to
    merge.

    :raises PdfConversionError: if @report cannot be reparsed, or is missing
        the ``<head>``, ``<body>``, or ``<ol class="toc-list">`` this expects
        — a caller/report mismatch, not a user-facing problem.
    """
    if not annexes:
        return report

    parser = etree.XMLParser(resolve_entities=False)
    try:
        root = etree.fromstring(report.fileContent, parser)
    except etree.XMLSyntaxError as e:
        raise PdfConversionError(
            f"Generated report could not be reparsed to merge annexes into. {e}"
        ) from e
    tree = root.getroottree()

    if (head := root.find(_tag("head"))) is None:
        raise PdfConversionError(
            "Generated report has no <head> element to add annex CSS to."
        )
    if (body := root.find(_tag("body"))) is None:
        raise PdfConversionError(
            "Generated report has no <body> element to append annexes to."
        )
    if (tocList := root.find(f".//{_tag('ol')}[@class='toc-list']")) is None:
        raise PdfConversionError(
            'Generated report has no <ol class="toc-list"> to add an annexes entry to.'
        )

    annexesItem = etree.SubElement(tocList, _tag("li"))
    etree.SubElement(annexesItem, _tag("span")).text = tocLabel
    annexesList = etree.SubElement(annexesItem, _tag("ul"))

    for annex in annexes:
        style = etree.SubElement(head, _tag("style"))
        style.set("type", "text/css")
        style.text = annex.head_css

        body.append(copy.deepcopy(annex.body))

        entry = etree.SubElement(annexesList, _tag("li"))
        link = etree.SubElement(entry, _tag("a"))
        link.set("href", f"#{annex.anchor_id}")
        link.text = annex.label

    _keepEmptyElementsOpen(root)
    merged = etree.tostring(tree, encoding="unicode", doctype=tree.docinfo.doctype)
    return FilelikeAndFileName(
        fileContent=merged.encode("UTF-8"), filename=report.filename
    )
