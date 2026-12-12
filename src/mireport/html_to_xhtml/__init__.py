"""Turning HTML from other tools into XHTML that Inline XBRL accepts.

Two things stand between a converter's output and a document that can join the
tagged report in an Inline XBRL Document Set:

1. **Well-formedness.** iXBRL 1.1 defines an Inline XBRL Document as a
   well-formed XML document (spec 3.1), and a Validating Conformant Processor
   accepts only documents rooted in ``{xhtml}html`` and valid against the
   XHTML + iXBRL schema (spec 3.3.1). Neither PDF converter's output survives
   an XML parser. pdf2htmlEX is the closer of the two — it self-closes its void
   elements and declares the XHTML namespace already — but it serves HTML5,
   whose content model lets a raw ``<`` sit inside ``<script>``, and its own
   copyright banner does exactly that. So output is re-parsed leniently and
   re-serialised as XHTML.

2. **Inline XBRL identity.** The same definition requires an Inline XBRL
   Document to contain Inline XBRL Elements, so a member declaring ``xmlns:ix``
   and nothing else is not one, and a processor drops it from the set — Arelle
   says so with an ``arelle:nonIxdsDocument`` warning, and the member would then
   travel in the zip but never reach the viewer. So an empty ``ix:header`` is
   injected, inside a ``display:none`` div as spec 8.1.2 recommends.
   It declares no facts, no contexts, no units and no schema references: the
   annex contributes page content, and the tagged report remains the sole source
   of XBRL data. Only one ``ix:header`` need carry anything across the whole set
   (spec 8.1.3), and the tagged report supplies it.

Script is removed outright, and that means every form of it: the ``<script>``
element (:func:`._hygiene._stripScripts`), event handler attributes and
``javascript:`` URLs (:func:`._hygiene._stripScripting`). The web app serves
the report and its document set members same-origin, so script surviving in an
annex built from an uploaded PDF, or in a text block from an uploaded Word
document, would run with the user's session.

Everything else here repairs a specific thing a real tool emits that the
XHTML *Strict* half of that schema rejects; none of it is precautionary.
``tests/integrationTests/test_real_pdf_converter.py`` proves the PDF rules, and
the Word ones each come from mammoth's own output (``<s>``, ``<u>``, a checkbox's
``<input>``, an ``<img>`` without ``alt``). What is *not* repaired is refused.

There is one tree, from parse to serialise, and nothing is re-parsed:

1. **Parse** (:func:`parseDocument`, :func:`parseFragment`). Try the input
   as XHTML, and if it is not well-formed, recover it with lxml's lenient HTML
   parser, then put every element in the XHTML namespace. From here on every
   element has a namespace, but its local name has not been checked.
2. **Make Strict** (:func:`._hygiene.makeElementsStrict`). *Strip* what can
   go without a trace: script, and attributes the schema does not define.
   *Modify* what has an exact Strict equivalent, such as ``<s>`` to a styled
   span. *Filter*: refuse whatever is still not Strict, or is Strict but has
   no place in a report.
3. **Assemble**, for a whole document only (:func:`normaliseDocument`):
   anchors, head and title, the body wrapper and the hidden ``ix:header``. A
   fragment that joins a report, such as a Word text block, gets no assembly,
   and it is refused if it holds a document's own elements
   (:func:`normaliseFragment`).
4. **Serialise**, once: :func:`documentToBytes` for a package member, or the
   text :func:`normaliseFragment` returns.

Refused means the conversion fails, naming the element. It is not translated,
because nothing here knows whether an unknown element was block or inline, and
a wrong guess gives a result that looks plausible but is subtly wrong. It is
not dropped either, because dropping is silent, and failing is how we find out
what the tools we use actually emit. The cost is bounded. For a PDF,
:mod:`mireport.pdf_converter._batch` warns and ships the PDF unconverted,
whereas the member would be rejected anyway, from inside a zip, as one warning
among hundreds. For a Word text block, the conversion stops with an error
naming the element, where otherwise the whole report would fail validation.

The filter guards against what we have not seen. Nothing it refuses comes from
the tools as we use them today: mammoth builds its HTML from the .docx model,
so it never emits Office's ``<o:p>``, and steps 2 and 3 handle all of the PDF
converters' known output. What the filter is for:

* **Prefixed names.** The HTML parser has no namespaces, so ``<o:p>``,
  ``<dc:title>`` or a literal ``<ix:header>`` becomes an element in the XHTML
  namespace whose local name holds a colon, which is not an XML name.
* **Other vocabularies**, such as the SVG and MathML that HTML embeds, or any
  namespace a well-formed input declares. These are refused by namespace, not
  by name, so a foreign element whose local name happens to be XHTML (an SVG
  ``<title>``, say) does not pass as XHTML.
* **HTML5 elements** that XHTML 1.0 Strict predates, such as ``<article>``,
  ``<section>``, ``<figure>`` and ``<video>``.
* **Strict but unwanted**: forms and their controls, ``<object>`` and
  ``<base>``.

So read tags with :func:`._tree.splitName` and its wrappers, not etree.QName,
which raises on a prefixed name before the filter can report it.
"""

from __future__ import annotations

from mireport.html_to_xhtml._document import (
    DocumentLabels,
    documentToBytes,
    normaliseDocument,
)
from mireport.html_to_xhtml._exceptions import XhtmlError
from mireport.html_to_xhtml._fragment import normaliseFragment
from mireport.html_to_xhtml._parse import parseDocument
from mireport.html_to_xhtml._tree import IX_NAMESPACE, XHTML_NAMESPACE

__all__ = [
    "IX_NAMESPACE",
    "XHTML_NAMESPACE",
    "DocumentLabels",
    "XhtmlError",
    "documentToBytes",
    "normaliseDocument",
    "normaliseFragment",
    "parseDocument",
]
