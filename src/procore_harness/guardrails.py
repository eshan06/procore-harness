"""Code-enforced guardrails on the person's request text.

Pure and side-effect free: no I/O, no override parameter of any kind.
"""

import unicodedata
from enum import Enum

_TRAILING_MARKS = ".,!?"
_OPEN_WORD = "nga"
_CLOSE_WORD = "mynga"


class Action(Enum):
    OPEN = "open"
    CLOSE = "close"


def _strip_invisible(text: str) -> str:
    # Category Cf covers zero-width space/joiner/non-joiner, word joiner, BOM,
    # and the soft hyphen.
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def blocked_actions(text: str) -> frozenset[Action]:
    """Return the actions the request text forbids.

    After removing invisible characters, "nga" standing alone blocks OPEN and
    "mynga" standing alone blocks CLOSE. Standing alone means separated from
    other text by whitespace or the start or end of the message, with any
    capitalization and at most one trailing . , ! or ?.
    """
    blocked: set[Action] = set()
    for token in _strip_invisible(text).split():
        if token[-1] in _TRAILING_MARKS:
            token = token[:-1]
        word = token.casefold()
        if word == _OPEN_WORD:
            blocked.add(Action.OPEN)
        elif word == _CLOSE_WORD:
            blocked.add(Action.CLOSE)
    return frozenset(blocked)
