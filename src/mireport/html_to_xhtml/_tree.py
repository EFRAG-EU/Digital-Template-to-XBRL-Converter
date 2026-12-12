"""Namespaces and the small lxml helpers every other module here uses."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lxml import etree

if TYPE_CHECKING:
    from collections.abc import Iterator

XHTML_NAMESPACE = "http://www.w3.org/1999/xhtml"
IX_NAMESPACE = "http://www.xbrl.org/2013/inlineXBRL"
XML_NAMESPACE = "http://www.w3.org/XML/1998/namespace"

_DOCUMENT_NAMESPACES = frozenset({XHTML_NAMESPACE, IX_NAMESPACE})


def clarkName(localName: str, namespace: str = XHTML_NAMESPACE) -> str:
    return f"{{{namespace}}}{localName}"


def descendants(root: etree._Element, localName: str) -> list[etree._Element]:
    return root.findall(f".//{clarkName(localName)}")


def elementsIn(root: etree._Element) -> Iterator[etree._Element]:
    """Every element in @root, skipping comments and processing instructions."""
    return (e for e in root.iter() if isinstance(e.tag, str))


def tagText(element: etree._Element) -> str:
    """@element's tag, which is text for every element elementsIn() yields.

    lxml types ``tag`` as ``str | bytes | bytearray | QName`` because comments and
    processing instructions carry a function there; narrow it once, here.
    """
    tag = element.tag
    if not isinstance(tag, str):
        raise TypeError(f"Element tag is not text: {tag!r}")
    return tag


def splitName(element: etree._Element) -> tuple[str, str]:
    """@element's namespace ("" for none) and local name.

    Split by hand, not with etree.QName, because a local name need not be an
    XML name until :func:`._hygiene._rejectUnknownElements` has run (see
    :mod:`mireport.html_to_xhtml`). QName raises ValueError on ``o:p`` before
    that check can name it.
    """
    namespace, brace, localName = tagText(element).rpartition("}")
    return (namespace[1:] if brace else ""), localName


def namespaceOf(element: etree._Element) -> str:
    return splitName(element)[0]


def localNameOf(element: etree._Element) -> str:
    """@element's name without its namespace."""
    return splitName(element)[1]


def isIxElement(element: etree._Element) -> bool:
    return namespaceOf(element) == IX_NAMESPACE


def xhtmlLocalNames(root: etree._Element) -> set[str]:
    """The local names of every element in @root in the XHTML namespace, for
    checking against the names XHTML allows."""
    return {
        localName
        for namespace, localName in map(splitName, elementsIn(root))
        if namespace == XHTML_NAMESPACE
    }


def foreignNames(root: etree._Element) -> set[str]:
    """The Clark names of every element in @root in neither the XHTML nor the
    Inline XBRL namespace."""
    return {
        tagText(element)
        for element in elementsIn(root)
        if namespaceOf(element) not in _DOCUMENT_NAMESPACES
    }


def removeKeepingTail(element: etree._Element) -> None:
    """Detach @element, leaving the text that followed it where it was."""
    if (parent := element.getparent()) is None:
        return
    if tail := element.tail:
        if (previous := element.getprevious()) is None:
            parent.text = (parent.text or "") + tail
        else:
            previous.tail = (previous.tail or "") + tail
    parent.remove(element)
