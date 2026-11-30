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


# Default_Ignorable_Code_Point ranges from Unicode DerivedCoreProperties.txt
# (Unicode 16.0). Python's unicodedata does not expose this property.
_DEFAULT_IGNORABLE: tuple[tuple[int, int], ...] = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)


def _is_invisible(ch: str) -> bool:
    """True for every C* character (control, format, private-use, unassigned, surrogate).

    Controls that count as whitespace (tab, newline, U+001C to U+001F, and so on) are left alone:
    they stay word separators, so no existing block changes.
    """
    code = ord(ch)
    return (unicodedata.category(ch)[0] == "C" and not ch.isspace()) or any(
        lo <= code <= hi for lo, hi in _DEFAULT_IGNORABLE
    )


def _strip_invisible(text: str) -> str:
    return "".join(ch for ch in text if not _is_invisible(ch))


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
