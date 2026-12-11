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

# Added to mammoth's default style map. mammoth drops underlining unless told
# otherwise, since on the web it suggests a link; in a report it is the
# author's emphasis, so it is kept, as <u>, which mireport makes XHTML Strict.
_STYLE_MAP = """
u => u
"""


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
