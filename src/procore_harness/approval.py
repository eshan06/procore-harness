"""The approval gate: show the exact planned write and ask y/N before it is sent.

The default answer is No. A run with no interactive stdin and no `--yes` means No. `--yes` skips
the question but still prints the call, so a scripted run leaves a record of what it sent.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass
from typing import Any, Protocol, TextIO

from procore_harness.guardrails import Action


@dataclass(frozen=True)
class PlannedCall:
    """One write the harness is about to send, described exactly as it will be sent."""

    action: Action
    method: str
    path: str
    params: dict[str, str]
    body_encoding: str
    body: dict[str, Any]
    title: str


class Approver(Protocol):
    """Decides whether a planned write may be sent."""

    def approve(self, plan: PlannedCall) -> bool: ...


def printable(text: str, *, keep_newlines: bool = False) -> str:
    """Escape control, invisible, and line-separator characters so outside text cannot rewrite
    the terminal or split one line into two."""
    return "".join(
        ch if _is_plain(ch) or (keep_newlines and ch == "\n") else f"\\u{ord(ch):04x}"
        for ch in text
    )


def _is_plain(ch: str) -> bool:
    category = unicodedata.category(ch)
    return category[0] != "C" and category not in ("Zl", "Zp")


def discard_pending_input(stdin: TextIO) -> None:
    """Throw away keys already waiting on a terminal, so only an answer typed after the question
    counts. Does nothing when stdin is not a terminal or the platform has no termios."""
    try:
        if not stdin.isatty():
            return
        import termios

        termios.tcflush(stdin.fileno(), termios.TCIFLUSH)
    except (ImportError, OSError, ValueError):  # no termios (Windows), or no real file descriptor
        return


def format_plan(plan: PlannedCall) -> str:
    query = "&".join(f"{k}={v}" for k, v in plan.params.items())
    body = json.dumps(plan.body, sort_keys=True)  # ASCII-only, so nothing hidden can show
    return "\n".join(
        [
            f"Planned Procore call ({plan.action.value}):",
            f"  {plan.method} {plan.path}?{query}",
            f"  body ({plan.body_encoding}): {body}",
            f"  ticket title: {printable(plan.title)}",
        ]
    )


class ConsoleApprover:
    """Prints the plan, then asks y/N on `stdin` unless `assume_yes` is set."""

    def __init__(
        self, stdin: TextIO, stdout: TextIO, *, interactive: bool, assume_yes: bool
    ) -> None:
        self._stdin = stdin
        self._stdout = stdout
        self._interactive = interactive
        self._assume_yes = assume_yes

    def approve(self, plan: PlannedCall) -> bool:
        print(format_plan(plan), file=self._stdout)
        if self._assume_yes:
            print("Approved by --yes.", file=self._stdout)
            return True
        if not self._interactive:
            print(
                "Declined: no interactive terminal to ask, and --yes was not given.",
                file=self._stdout,
            )
            return False
        self._stdout.write("Send this call? [y/N] ")
        self._stdout.flush()
        discard_pending_input(self._stdin)  # an answer typed before the plan was seen is not one
        answer = self._stdin.readline().strip().casefold()
        approved = answer in {"y", "yes"}
        if not approved:
            print("Declined.", file=self._stdout)
        return approved
