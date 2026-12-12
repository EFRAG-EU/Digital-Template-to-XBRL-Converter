"""Exceptions for turning HTML into XHTML.

Rooted in ``MIReportException``, as the converters' own exceptions are, so they
sit in the same hierarchy as everything else that can go wrong in a conversion.
"""

from __future__ import annotations

from functools import wraps
from typing import TYPE_CHECKING, ParamSpec, TypeVar

from lxml import etree

from mireport.exceptions import MIReportException

if TYPE_CHECKING:
    from collections.abc import Callable

_P = ParamSpec("_P")
_R = TypeVar("_R")


class XhtmlError(MIReportException):
    """Raised when HTML could not be made into valid XHTML.

    @problem says what is wrong, as the end of a sentence about the HTML ("was
    empty.", "contains elements XHTML Strict does not define: …"). Only the
    caller knows where the HTML came from, so :meth:`about` lets it say so.
    """

    def __init__(self, problem: str) -> None:
        super().__init__(f"The HTML {problem}")
        self.problem = problem

    def about(self, source: str) -> str:
        """The message, with @source (such as "Converted PDF output") as what
        the problem is with."""
        return f"{source} {self.problem}"


def raisingXhtmlError(function: Callable[_P, _R]) -> Callable[_P, _R]:
    """Make @function raise whatever lxml raises as an :class:`XhtmlError`.

    Rewriting a foreign document is exactly the kind of work that turns an
    unexpected input into a raw lxml ValueError, and a failed conversion must
    reach the user as one: a converted PDF failing is a warning, never an
    exception reaching a request. An XhtmlError of @function's own passes
    through unchanged.
    """

    @wraps(function)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return function(*args, **kwargs)
        except (ValueError, etree.LxmlError) as e:
            raise XhtmlError(f"could not be turned into XHTML. {e}") from e

    return wrapper
