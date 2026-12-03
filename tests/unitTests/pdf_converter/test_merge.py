"""Tests for turning one normalised, converted PDF into a mergeable annex, and
for splicing that annex into a finished report.

See the module docstring of :mod:`mireport.pdf_converter._merge` for why each
of these is needed: id uniqueness is a document-wide XML constraint that
survives even once the annex shares a document with the report, and CSS
isolation (``@scope`` plus an unlayered reset) is what stops the annex's own
styling leaking onto — or being overridden by — the report around it.
"""

from __future__ import annotations

import re

import pytest
from lxml import etree

from mireport.filesupport import FilelikeAndFileName
from mireport.html_to_xhtml import normaliseDocument, parseDocument
from mireport.pdf_converter import ANNEX_LABELS, PdfConversionError
from mireport.pdf_converter._merge import (
    ANNEX_CLASS,
    LANDSCAPE_CLASS,
    MergedAnnex,
    buildMergedAnnex,
    mergeAnnexesIntoReport,
)

XHTML = "http://www.w3.org/1999/xhtml"


def _tag(localName: str) -> str:
    return f"{{{XHTML}}}{localName}"


ANNEX_SOURCE = b"""<!DOCTYPE html>
<html><head><meta charset=utf-8>
<style type="text/css">
.pf{position:relative;background-color:white}
#special{color:red}
</style>
</head>
<body>
<div id="page-container">
<div class="pf" data-page-no=1>
<div class="t" id="special">Converted annex &amp; appendix</div>
<a href="#special">jump</a>
</div>
</div>
</body>
</html>
"""


def _normalisedAnnex(source: bytes = ANNEX_SOURCE) -> etree._Element:
    """A fresh tree each time: building an annex moves its body content."""
    return normaliseDocument(parseDocument(source), ANNEX_LABELS, injectIxHeader=False)


def _html(annex: MergedAnnex) -> str:
    return etree.tostring(annex.body, encoding="unicode")


@pytest.fixture
def annex():
    return buildMergedAnnex(_normalisedAnnex(), index=1, label="annex1.pdf")


@pytest.fixture
def bodyRoot(annex):
    return annex.body


class TestAnchorAndLabel:
    def test_anchor_id_is_derived_from_the_index(self, annex) -> None:
        assert annex.anchor_id == "pdf-annex-1"

    def test_label_is_the_original_filename(self, annex) -> None:
        assert annex.label == "annex1.pdf"

    def test_different_index_gives_a_different_anchor(self) -> None:
        other = buildMergedAnnex(_normalisedAnnex(), index=2, label="annex1.pdf")
        assert other.anchor_id == "pdf-annex-2"


class TestBodyFragment:
    def test_root_carries_the_anchor_id(self, bodyRoot) -> None:
        assert bodyRoot.get("id") == "pdf-annex-1"

    def test_root_carries_the_annex_class(self, bodyRoot) -> None:
        assert bodyRoot.get("class") == ANNEX_CLASS

    def test_root_is_in_the_xhtml_namespace(self, bodyRoot) -> None:
        assert bodyRoot.tag == _tag("div")

    def test_no_prefixed_elements(self, annex) -> None:
        """A stray auto-generated namespace prefix would still be valid XML,
        but every element belongs in the same (default) XHTML namespace as the
        report it joins."""
        assert "<html:" not in _html(annex)
        assert ":div" not in _html(annex).replace("</div>", "")

    def test_original_content_survives(self, annex) -> None:
        assert "Converted annex &amp; appendix" in _html(annex)

    def test_ids_are_renamed_unique_to_this_annex(self, bodyRoot) -> None:
        ids = [e.get("id") for e in bodyRoot.iter() if e.get("id") is not None]
        assert "special" not in ids
        assert "pdf-annex-1-special" in ids

    def test_two_annexes_from_the_same_source_do_not_collide(self) -> None:
        first = buildMergedAnnex(_normalisedAnnex(), index=1, label="a.pdf")
        second = buildMergedAnnex(_normalisedAnnex(), index=2, label="b.pdf")
        assert "pdf-annex-1-special" in _html(first)
        assert "pdf-annex-2-special" in _html(second)
        assert "pdf-annex-2-special" not in _html(first)

    def test_same_document_href_is_rewritten_to_match(self, annex) -> None:
        assert 'href="#pdf-annex-1-special"' in _html(annex)
        assert 'href="#special"' not in _html(annex)


class TestScopedCss:
    def test_wrapped_in_scope_to_the_anchor(self, annex) -> None:
        assert "@scope (#pdf-annex-1)" in annex.head_css

    def test_no_layer_is_used(self, annex) -> None:
        """An unlayered reset must beat the report's own unlayered rules, and
        an unlayered annex rule must not lose to them either — so nothing here
        is layered. See the module docstring."""
        assert "@layer" not in annex.head_css

    def test_container_reset_precedes_the_scoped_rules(self, annex) -> None:
        resetIndex = annex.head_css.index("#pdf-annex-1 { all: revert; }")
        scopeIndex = annex.head_css.index("@scope (#pdf-annex-1)")
        assert resetIndex < scopeIndex

    def test_link_states_are_reset(self, annex) -> None:
        for state in ("a", "a:link", "a:visited", "a:hover"):
            assert f"#pdf-annex-1 {state}" in annex.head_css

    def test_id_selector_is_renamed_to_match(self, annex) -> None:
        assert "#pdf-annex-1-special" in annex.head_css

    def test_original_id_selector_does_not_survive_unrenamed(self, annex) -> None:
        # No "#special" that is not part of the longer renamed selector.
        assert not re.search(r"(?<!-)#special\b", annex.head_css)

    def test_class_selectors_are_left_alone(self, annex) -> None:
        """Isolation for class selectors comes from @scope, not renaming."""
        assert ".pf{" in annex.head_css

    def test_style_elements_do_not_appear_in_the_body_fragment(self, annex) -> None:
        assert "<style" not in _html(annex)

    def test_two_annexes_get_distinct_resets(self) -> None:
        first = buildMergedAnnex(_normalisedAnnex(), index=1, label="a.pdf")
        second = buildMergedAnnex(_normalisedAnnex(), index=2, label="b.pdf")
        assert "#pdf-annex-1 { all: revert; }" in first.head_css
        assert "#pdf-annex-2 { all: revert; }" in second.head_css
        assert "pdf-annex-2" not in first.head_css

    def test_pages_look_like_the_reports_on_screen_only(self, annex) -> None:
        """Print keeps pdf2htmlEX's own page breaks and no shadow."""
        screen = annex.head_css[annex.head_css.index("@media screen") :]
        screen = screen[: screen.index("@media print")]
        assert "#pdf-annex-1 .pf { margin: 10mm auto;" in screen
        assert "body.theme-dark #pdf-annex-1 .pf" in screen

    def test_pages_print_at_real_size_on_a4(self, annex) -> None:
        """pdf2htmlEX's print CSS is 4/3 too big."""
        printed = annex.head_css[annex.head_css.index("@media print") :]
        assert "#pdf-annex-1 .pf { zoom: 0.75; page: pdf-annex-portrait; }" in printed
        assert "@page pdf-annex-portrait { size: A4 portrait; margin: 0; }" in printed
        assert "@page pdf-annex-landscape { size: A4 landscape; margin: 0; }" in printed


# pdf2htmlEX's page size classes: screen rules in px, then print ones in pt.
PAGES_SOURCE = b"""<!DOCTYPE html>
<html><head><meta charset=utf-8>
<style type="text/css">.w0{width:793.919802px;}.h0{height:1122.666386px;}
.w1{width:1122.666386px;}.h1{height:793.919802px;}</style>
<style type="text/css">@media print{.w0{width:793.920000pt;}.h0{height:1122.666667pt;}}</style>
</head><body><div class="pf w0 h0">Portrait</div><div class="pf w1 h1">Landscape</div>
<div class="t h1">Not a page</div></body></html>"""


def test_landscape_pages_are_marked_to_print_landscape() -> None:
    annex = buildMergedAnnex(_normalisedAnnex(PAGES_SOURCE), index=1, label="a.pdf")
    classes = [e.get("class") for e in annex.body.iter() if e.get("class")]
    assert classes[1:] == ["pf w0 h0", f"pf w1 h1 {LANDSCAPE_CLASS}", "t h1"]


FONTS_SOURCE = b"""<!DOCTYPE html>
<html><head><meta charset=utf-8>
<style type="text/css">@font-face{font-family:ff1;src:url(data:font/woff;base64,AA==)}
.ff0{font-family:sans-serif;}.ff1{font-family:ff1;line-height:1}</style>
<style type="text/css">@media print{.x{font:12px ff1, serif}}</style>
</head><body><p class="ff1">Text</p></body></html>"""


class TestFontFamilies:
    """pdf2htmlEX names its fonts ff1, ff2, ... in every PDF, and @scope
    doesn't confine a font face, so each annex's are renamed its own."""

    @pytest.fixture
    def css(self) -> str:
        normalised = _normalisedAnnex(FONTS_SOURCE)
        return buildMergedAnnex(normalised, index=2, label="a.pdf").head_css

    def test_font_faces_are_renamed(self, css) -> None:
        assert "@font-face{font-family:pdf-annex-2-ff1;" in css

    def test_uses_follow_across_style_elements_and_media(self, css) -> None:
        assert ".ff1{font-family:pdf-annex-2-ff1;" in css
        assert "font:12px pdf-annex-2-ff1, serif" in css

    def test_other_families_and_class_names_are_left_alone(self, css) -> None:
        assert ".ff0{font-family:sans-serif;}" in css
        # No ff1 left but in the class selector .ff1 and the renamed family.
        assert not re.search(r"(?<![-.\w])ff1\b", css)


class TestNoStylesAtAll:
    def test_handles_an_annex_with_no_style_element(self) -> None:
        normalised = _normalisedAnnex(b"<html><body><p>No CSS here</p></body></html>")
        annex = buildMergedAnnex(normalised, index=3, label="plain.pdf")
        assert "No CSS here" in _html(annex)
        assert "@scope (#pdf-annex-3)" in annex.head_css


# Shaped like pdf2htmlEX's stock template, its full-window viewer and all.
VIEWER_SOURCE = b"""<!DOCTYPE html>
<html><head><meta charset=utf-8>
<style type="text/css">#page-container{position:absolute;top:0;left:0}</style>
</head>
<body>
<div id="sidebar"><div id="outline"><a href="#pf1">Heading</a></div></div>
<div id="page-container">
<div id="pf1" class="pf" data-page-no=1><div class="pc">One</div></div>
<div id="pf2" class="pf" data-page-no=2><div class="pc">Two</div></div>
</div>
<div class="loading-indicator"><img alt="" src="data:image/gif;base64,R0lGODlhAQABAAAAACw="></div>
</body>
</html>
"""


class TestViewerDropped:
    """pdf2htmlEX's viewer fills the browser window, so merged into a report it
    covers the report itself. Only its pages are kept."""

    @pytest.fixture
    def body(self) -> etree._Element:
        return buildMergedAnnex(
            _normalisedAnnex(VIEWER_SOURCE), index=1, label="annex1.pdf"
        ).body

    def test_the_viewer_goes(self, body) -> None:
        ids = {e.get("id") for e in body.iter() if e.get("id")}
        assert not {"page-container", "sidebar", "outline"} & {
            i.removeprefix("pdf-annex-1-") for i in ids
        }
        assert not body.xpath("//*[contains(@class, 'loading-indicator')]")
        assert "Heading" not in etree.tostring(body, encoding="unicode")

    def test_the_pages_stay_in_order_directly_in_the_annex(self, body) -> None:
        assert [page.get("id") for page in body] == [
            "pdf-annex-1-pf1",
            "pdf-annex-1-pf2",
        ]
        assert [page.xpath("string()") for page in body] == ["One", "Two"]

    def test_the_viewers_css_is_left_to_match_nothing(self) -> None:
        annex = buildMergedAnnex(
            _normalisedAnnex(VIEWER_SOURCE), index=1, label="a.pdf"
        )
        assert "#page-container" in annex.head_css
        assert "pdf-annex-1-page-container" not in annex.head_css

    @pytest.mark.parametrize(
        "body",
        [
            b'x<div id="page-container">a<div class="pf">P</div>b</div>c',
            b'<i>x</i><div id="page-container">a<div class="pf">P</div>b</div>c',
            b'x<div id="sidebar">gone</div>a<div class="pf">P</div>b<div class="loading-indicator"></div>c',
        ],
    )
    def test_no_text_is_lost_or_reordered(self, body: bytes) -> None:
        html = b"<html><body>" + body + b"</body></html>"
        annex = buildMergedAnnex(_normalisedAnnex(html), index=1, label="a.pdf")
        assert annex.body.xpath("string()") == "xaPbc"

    def test_other_content_is_left_alone(self) -> None:
        normalised = _normalisedAnnex(
            b'<html><body><div id="page1"><p>Text</p></div> tail</body></html>'
        )
        annex = buildMergedAnnex(normalised, index=1, label="plain.pdf")
        assert [e.get("id") for e in annex.body] == ["pdf-annex-1-page1"]
        assert "Text" in _html(annex)


def _annex(anchor_id: str = "pdf-annex-1", label: str = "annex1.pdf") -> MergedAnnex:
    return MergedAnnex(
        anchor_id=anchor_id,
        label=label,
        body=etree.fromstring(
            f'<div xmlns="{XHTML}" id="{anchor_id}" class="{ANNEX_CLASS}">'
            "Annex body</div>"
        ),
        head_css=f"@scope (#{anchor_id}) {{ p {{ color: red }} }}",
    )


def _report(*, withToc: bool = True) -> FilelikeAndFileName:
    toc = (
        '<div class="page toc-page" id="table-of-contents">'
        '<ol class="toc-list"><li><span>G</span><ul>'
        '<li><a href="#section-class0">S1</a></li></ul></li></ol></div>'
        if withToc
        else ""
    )
    html = (
        f'<html xmlns="{XHTML}"><head><title>t</title></head>'
        f'<body>{toc}<div class="page">content</div></body></html>'
    )
    return FilelikeAndFileName(fileContent=html.encode("utf-8"), filename="r.html")


def _reportWithoutHead() -> FilelikeAndFileName:
    html = f'<html xmlns="{XHTML}"><body>no head here</body></html>'
    return FilelikeAndFileName(fileContent=html.encode("utf-8"), filename="r.html")


def _reportWithoutBody() -> FilelikeAndFileName:
    html = f'<html xmlns="{XHTML}"><head></head></html>'
    return FilelikeAndFileName(fileContent=html.encode("utf-8"), filename="r.html")


class TestMergeAnnexesIntoReport:
    """Splicing one or more MergedAnnex into a finished report's own bytes."""

    def test_empty_annexes_returns_the_same_object(self) -> None:
        report = _report()
        assert mergeAnnexesIntoReport(report, []) is report

    def test_filename_is_unchanged(self) -> None:
        result = mergeAnnexesIntoReport(_report(), [_annex()])
        assert result.filename == "r.html"

    def test_doctype_is_preserved(self) -> None:
        html = b"<!DOCTYPE html>\n" + _report().fileContent
        report = FilelikeAndFileName(fileContent=html, filename="r.html")
        result = mergeAnnexesIntoReport(report, [_annex()])
        assert result.fileContent.startswith(b"<!DOCTYPE html>")

    def test_annex_body_is_appended_to_the_body(self) -> None:
        result = mergeAnnexesIntoReport(_report(), [_annex()])
        content = result.fileContent.decode("utf-8")
        assert 'id="pdf-annex-1"' in content
        assert "Annex body" in content

    def test_annex_css_is_appended_to_the_head(self) -> None:
        annex = _annex()
        result = mergeAnnexesIntoReport(_report(), [annex])
        root = etree.fromstring(result.fileContent)
        head = root.find(f"{{{XHTML}}}head")
        styles = [s.text for s in head.findall(f"{{{XHTML}}}style")]
        assert annex.head_css in styles

    def test_toc_entry_is_added_under_an_annexes_heading(self) -> None:
        result = mergeAnnexesIntoReport(_report(), [_annex()])
        content = result.fileContent.decode("utf-8")
        assert "<span>Annexes</span>" in content
        assert 'href="#pdf-annex-1"' in content
        assert ">annex1.pdf<" in content

    def test_toc_label_is_configurable(self) -> None:
        result = mergeAnnexesIntoReport(_report(), [_annex()], tocLabel="Appendices")
        content = result.fileContent.decode("utf-8")
        assert "<span>Appendices</span>" in content

    def test_existing_toc_entries_are_preserved(self) -> None:
        result = mergeAnnexesIntoReport(_report(), [_annex()])
        content = result.fileContent.decode("utf-8")
        assert 'href="#section-class0"' in content

    def test_an_annex_can_be_merged_into_more_than_one_report(self) -> None:
        annex = _annex()
        for _ in range(2):
            content = mergeAnnexesIntoReport(_report(), [annex]).fileContent
            assert b"Annex body" in content
        assert annex.body.getparent() is None  # still the annex's, not a report's

    def test_handles_several_annexes_independently(self) -> None:
        first, second = _annex("pdf-annex-1", "a.pdf"), _annex("pdf-annex-2", "b.pdf")
        result = mergeAnnexesIntoReport(_report(), [first, second])
        content = result.fileContent.decode("utf-8")
        assert 'id="pdf-annex-1"' in content
        assert 'id="pdf-annex-2"' in content
        assert first.head_css in content
        assert second.head_css in content
        assert content.count("<li>") >= 3  # existing entry + 2 annex entries

    def test_raises_if_there_is_no_head(self) -> None:
        with pytest.raises(PdfConversionError, match="<head>"):
            mergeAnnexesIntoReport(_reportWithoutHead(), [_annex()])

    def test_raises_if_there_is_no_body(self) -> None:
        with pytest.raises(PdfConversionError, match="<body>"):
            mergeAnnexesIntoReport(_reportWithoutBody(), [_annex()])

    def test_raises_if_there_is_no_toc(self) -> None:
        with pytest.raises(PdfConversionError, match="toc-list"):
            mergeAnnexesIntoReport(_report(withToc=False), [_annex()])

    def test_raises_on_unparseable_report_bytes(self) -> None:
        report = FilelikeAndFileName(
            fileContent=b"not xml at all <<<", filename="r.html"
        )
        with pytest.raises(PdfConversionError):
            mergeAnnexesIntoReport(report, [_annex()])


class TestReadAsHtml:
    """The merged report is an .html file, so a browser parses it as HTML,
    where a self-closed ``<div/>`` is only a start tag."""

    def _pages(self) -> MergedAnnex:
        return MergedAnnex(
            anchor_id="pdf-annex-1",
            label="annex1.pdf",
            body=etree.fromstring(
                f'<div xmlns="{XHTML}" id="pdf-annex-1" class="{ANNEX_CLASS}">'
                '<div class="pf"><div class="pi"/></div>'
                '<div class="pf"><br/><img src="p.png" alt=""/></div></div>'
            ),
            head_css="",
        )

    def test_empty_elements_get_an_end_tag(self) -> None:
        """Self-closed, pdf2htmlEX's empty end-of-page div would swallow every
        page after it. (lxml's own HTML parser honours ``<div/>``, unlike a
        browser's, so this checks the bytes rather than a parse.)"""
        import re

        content = mergeAnnexesIntoReport(_report(), [self._pages()]).fileContent
        assert b'<div class="pi"></div>' in content
        assert not re.search(rb"<div\b[^>]*/>", content)

    def test_void_elements_stay_self_closed(self) -> None:
        content = mergeAnnexesIntoReport(_report(), [self._pages()]).fileContent
        assert b"<br/>" in content
        assert b"</img>" not in content
