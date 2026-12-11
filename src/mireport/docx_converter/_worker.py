"""Converts the .docx on stdin, with the id prefix given as the only argument,
writing the HTML and mammoth's messages to stdout as JSON.

:func:`mireport.docx_converter.convertDocxToHtml` runs this file by its path in
a child process it can kill, so it imports only the standard library and
mammoth, never the mireport package. In-process, it calls :func:`convert`.
"""

import json
import sys
from io import BytesIO
from typing import IO

import mammoth

# The heading each Word paragraph style becomes. mammoth makes Heading 1 an
# <h1>, but the report's title is its one <h1>, so every Word heading moves down
# a level, and Heading 5 and 6 share <h6>. Word's Title and Subtitle, which
# mammoth leaves as paragraphs, join Heading 1 and 2; "Heading" is Apple Pages'.
_HEADING_LEVELS = {
    "Title": 2,
    "Heading": 2,
    "Heading 1": 2,
    "Subtitle": 3,
    "Heading 2": 3,
    "Heading 3": 4,
    "Heading 4": 5,
    "Heading 5": 6,
    "Heading 6": 6,
}

# Takes precedence over mammoth's default style map. A paragraph style is
# matched by its id and by its name, in either case, as mammoth's own rules do.
# mammoth drops underlining unless told otherwise, since on the web it suggests
# a link; in a report it is the author's emphasis, so it is kept, as <u>, which
# mireport makes XHTML Strict.
_STYLE_MAP = "\n".join(
    [
        f"{selector} => h{level}:fresh"
        for name, level in _HEADING_LEVELS.items()
        for selector in (
            f"p.{name.replace(' ', '')}",
            f"p[style-name='{name}']",
            f"p[style-name='{name.lower()}']",
        )
    ]
    + ["u => u"]
)


def convert(docx: IO[bytes], idPrefix: str) -> tuple[str, list[str]]:
    """mammoth's HTML for @docx, every id it writes starting @idPrefix, and its
    messages about it."""
    result = mammoth.convert_to_html(docx, id_prefix=idPrefix, style_map=_STYLE_MAP)
    return result.value, [message.message for message in result.messages]


def main() -> None:
    html, messages = convert(BytesIO(sys.stdin.buffer.read()), idPrefix=sys.argv[1])
    json.dump({"html": html, "messages": messages}, sys.stdout)


if __name__ == "__main__":
    main()
