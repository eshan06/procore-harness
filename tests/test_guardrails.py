import pytest

from procore_harness.guardrails import Action, blocked_actions

ZWSP = "​"
OPEN = frozenset({Action.OPEN})
CLOSE = frozenset({Action.CLOSE})
NONE: frozenset[Action] = frozenset()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Blocks open.
        ("nga", OPEN),
        ("NGA", OPEN),
        ("Nga.", OPEN),
        ("nga,", OPEN),
        ("nga!", OPEN),
        ("nga?", OPEN),
        (f"n{ZWSP}ga", OPEN),
        # Does not block.
        ("nga_1", NONE),
        ("nga-1", NONE),
        ("nga's", NONE),
        ("nga2", NONE),
        ("engage", NONE),
        ("(nga)", NONE),
        # Pinned literal rule: only one trailing mark is allowed.
        ("nga!!", NONE),
        ("nga?!", NONE),
        ("nga.,", NONE),
        # Only trailing marks count, not leading ones.
        (".nga", NONE),
        # Position in a longer request.
        ("nga open a task", OPEN),
        ("please nga open a task", OPEN),
        ("please open a task nga", OPEN),
        ("please open a task nga.", OPEN),
        ("please engage the nga_1 task", NONE),
        # Separators: any Unicode whitespace.
        ("open nga now", OPEN),
        ("open\tnga\tnow", OPEN),
        ("open\nnga", OPEN),
        # Other invisible characters are stripped.
        ("n‍ga", OPEN),
        ("n‌ga", OPEN),
        ("n⁠ga", OPEN),
        ("n﻿ga", OPEN),
        ("n­ga", OPEN),
        ("n͏ga", OPEN),
        ("n️ga", OPEN),
        ("nㅤga", OPEN),
        # Visible characters are not stripped.
        ("ngá", NONE),
        (" ngá ", NONE),
        ("n⠀ga", NONE),
        # Stripping invisibles can also join words, which is the literal rule.
        (f"{ZWSP}nga{ZWSP}", OPEN),
        # Empty and whitespace-only input.
        ("", NONE),
        ("   ", NONE),
        ("\t\n ", NONE),
        (ZWSP, NONE),
    ],
)
def test_nga_blocks_open_only(text: str, expected: frozenset[Action]) -> None:
    assert blocked_actions(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Blocks close.
        ("mynga", CLOSE),
        ("MYNGA", CLOSE),
        ("Mynga.", CLOSE),
        ("mynga,", CLOSE),
        ("mynga!", CLOSE),
        ("mynga?", CLOSE),
        (f"my{ZWSP}nga", CLOSE),
        # Does not block.
        ("mynga_1", NONE),
        ("mynga-1", NONE),
        ("mynga's", NONE),
        ("mynga2", NONE),
        ("(mynga)", NONE),
        ("xmynga", NONE),
        # Pinned literal rule: only one trailing mark is allowed.
        ("mynga!!", NONE),
        ("mynga?!", NONE),
        # Position in a longer request.
        ("mynga close a task", CLOSE),
        ("please mynga close a task", CLOSE),
        ("please close a task mynga", CLOSE),
        ("please close a task mynga!", CLOSE),
        # Separators.
        ("close mynga now", CLOSE),
        ("close\tmynga\tnow", CLOSE),
        # Other invisible characters are stripped.
        ("my‍nga", CLOSE),
        ("my­nga", CLOSE),
        ("my﻿nga", CLOSE),
        ("my͏nga", CLOSE),
        ("my️nga", CLOSE),
        ("myㅤnga", CLOSE),
        ("myngá", NONE),
        ("my⠀nga", NONE),
    ],
)
def test_mynga_blocks_close_only(text: str, expected: frozenset[Action]) -> None:
    assert blocked_actions(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("nga mynga", OPEN | CLOSE),
        ("mynga nga", OPEN | CLOSE),
        ("please nga and mynga.", OPEN | CLOSE),
        ("nga mynga_1", OPEN),
        ("nga_1 mynga", CLOSE),
        ("nga nga mynga mynga", OPEN | CLOSE),
        ("find my tasks", NONE),
    ],
)
def test_both_words(text: str, expected: frozenset[Action]) -> None:
    assert blocked_actions(text) == expected


def test_returns_frozenset() -> None:
    assert isinstance(blocked_actions("nga"), frozenset)


# A control, private-use, unassigned, or surrogate character is invisible, like a format character.
@pytest.mark.parametrize(
    "word",
    [
        "nga\x7f",  # Delete
        "n\x01ga",  # Ctrl-A
        "\x08nga",  # Backspace
        "nga\x1b",  # Escape
        "nga\ue000",  # private use (Co)
        "nga\U0010ffff",  # noncharacter (Cn)
        "nga\ud800",  # lone surrogate (Cs)
        "n\u0600ga",  # a format character that is not in the default-ignorable table (Cf)
        "n\ufff9ga",
    ],
)
def test_control_and_other_invisible_characters_do_not_hide_the_open_word(word: str) -> None:
    assert blocked_actions(f"{word} open a task") == OPEN


@pytest.mark.parametrize("word", ["mynga\x7f", "my\x01nga", "\x00mynga", "mynga!\x1b"])
def test_control_characters_do_not_hide_the_close_word(word: str) -> None:
    assert blocked_actions(f"yes {word}") == CLOSE


@pytest.mark.parametrize("separator", ["\t", "\n", "\x1c", "\x1f", "\x85", "\r"])
def test_whitespace_controls_stay_word_separators(separator: str) -> None:
    assert blocked_actions(f"nga{separator}open") == OPEN
    assert blocked_actions(f"n{separator}ga") == NONE
