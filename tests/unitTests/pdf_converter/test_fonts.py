"""Tests for the fonts a PDF's text is shown in when pdf2htmlEX could not
rebuild its own: see :mod:`mireport.pdf_converter._fonts`."""

from __future__ import annotations

import base64

import pytest
from PIL import ImageFont

from mireport.pdf_converter._fonts import (
    StandIn,
    fontName,
    standInFonts,
    standInFor,
)


@pytest.fixture(scope="module")
def aileron() -> bytes:
    """Pillow's own default font, Aileron Regular: a real font to read."""
    font = ImageFont.load_default()
    if not isinstance(font, ImageFont.FreeTypeFont):
        pytest.skip("Pillow built without FreeType")
    return font.font_bytes


def _pdf2htmlEx(data: bytes) -> str:
    """CSS shaped like pdf2htmlEX's for one embedded font, @data."""
    url = f"data:application/font-woff;base64,{base64.b64encode(data).decode()}"
    return (
        f"@font-face{{font-family:ff1;src:url('{url}')format(\"woff\");}}\n"
        ".ff0{font-family:sans-serif;visibility:hidden;}"
        ".ff1{font-family:ff1;line-height:0.9;font-style:normal;"
        "font-weight:normal;visibility:visible;}"
    )


class TestStandInFor:
    @pytest.mark.parametrize(
        ("family", "style", "expected"),
        [
            ("Calibri", "Regular", StandIn('"Calibri",sans-serif', "normal", "normal")),
            ("Calibri", "Bold", StandIn('"Calibri",sans-serif', "bold", "normal")),
            ("Times New Roman", "Bold Italic", StandIn('"Times New Roman",serif', "bold", "italic")),
            ("Courier New", "Regular", StandIn('"Courier New",monospace', "normal", "normal")),
            ("PT Sans", "Oblique", StandIn('"PT Sans",sans-serif', "normal", "italic")),
            ("Noto Sans Mono", "Regular", StandIn('"Noto Sans Mono",monospace', "normal", "normal")),
            ("Source Serif Pro", "Semibold", StandIn('"Source Serif Pro",serif', "bold", "normal")),
            ("Arial Black", "Regular", StandIn('"Arial Black",sans-serif', "bold", "normal")),
            ("", "", StandIn("sans-serif", "normal", "normal")),
        ],
    )  # fmt: skip
    def test_kind_weight_and_slant_come_from_the_name(
        self, family: str, style: str, expected: StandIn
    ) -> None:
        assert standInFor(family, style) == expected

    def test_a_quote_in_the_name_is_escaped(self) -> None:
        assert standInFor('A"B', "").family == '"A\\"B",sans-serif'


class TestFontName:
    def test_reads_the_name_table(self, aileron: bytes) -> None:
        assert fontName(aileron) == ("Aileron", "Regular")

    @pytest.mark.parametrize("data", [b"", b"\x00", b"wOFF not really"])
    def test_nothing_from_what_is_not_a_font(self, data: bytes) -> None:
        assert fontName(data) == ("", "")


class TestStandInFonts:
    def test_font_faces_are_dropped(self, aileron: bytes) -> None:
        (css,) = standInFonts([_pdf2htmlEx(aileron)])
        assert "@font-face" not in css
        assert "base64" not in css

    def test_text_is_shown_in_the_font_named_then_its_kind(
        self, aileron: bytes
    ) -> None:
        (css,) = standInFonts([_pdf2htmlEx(aileron)])
        assert (
            '.ff1{font-family:"Aileron",sans-serif;line-height:0.9;'
            "font-style:normal;font-weight:normal;visibility:visible;}"
        ) in css

    def test_weight_and_slant_are_added_when_missing(self) -> None:
        unreadable = "@font-face{font-family:ff1;src:url(data:font/woff;base64,AA==)}"
        (css,) = standInFonts([f"{unreadable}.ff1{{font-family:ff1;line-height:0.9;}}"])
        assert (
            ".ff1{font-family:sans-serif;line-height:0.9;"
            "font-style:normal;font-weight:normal;}"
        ) in css

    def test_uses_follow_across_style_elements_and_media(self, aileron: bytes) -> None:
        _, printed = standInFonts(
            [_pdf2htmlEx(aileron), "@media print{.ff1{font-family:ff1;}}"]
        )
        assert '@media print{.ff1{font-family:"Aileron",sans-serif;' in printed

    def test_page_rules_in_media_are_left_alone(self, aileron: bytes) -> None:
        """pdf2htmlEX's print CSS: an @page, of declarations, beside rules."""
        _, printed = standInFonts(
            [_pdf2htmlEx(aileron), "@media print{@page{margin:0}.ff1{font-family:ff1}}"]
        )
        assert "@page{margin:0}" in printed
        assert '.ff1{font-family:"Aileron",sans-serif;' in printed

    def test_other_families_and_rules_are_left_alone(self, aileron: bytes) -> None:
        (css,) = standInFonts([_pdf2htmlEx(aileron) + "p{font-family:serif}"])
        assert ".ff0{font-family:sans-serif;visibility:hidden;}" in css
        assert "p{font-family:serif}" in css

    def test_css_without_font_faces_is_unchanged(self) -> None:
        texts = [".a{font-family:ff1}", ""]
        assert standInFonts(texts) == texts
