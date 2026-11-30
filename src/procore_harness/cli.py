"""Command line entry point: procore-harness "<request>" [--project-id N] [--yes] [--dry-run].

`procore-harness demo [--project-id N] [--yes]` runs the four-step demo (see demo.py).
A reply that ends in a question is followed by a prompt for the person's answer when interactive
(a TTY and no --yes); the run continues in the same conversation and an empty reply ends it.
Exit codes: 0 done, 2 refused by a guardrail, 3 declined at approval, 1 error, 130 interrupted.
Exit 0 means the run ended normally, not that the requested write happened.
Exit 2 means the request text contains a guardrail word and the run completed no write; the
blocked actions are always named in a notice, whatever the exit code.
Every run ends with one line, built from the harness's own records, naming the tasks it opened
and closed.
Everything the run needs from outside (environment, streams, HTTP client, model) can be injected
so tests drive the real entry point offline.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NoReturn, TextIO

import httpx
from dotenv import dotenv_values
from openai import OpenAI

from procore_harness.agent import Outcome, run_agent
from procore_harness.approval import ConsoleApprover, discard_pending_input, printable
from procore_harness.config import ConfigError, Settings, load_settings
from procore_harness.demo import run_demo
from procore_harness.guardrails import blocked_actions
from procore_harness.model import Model, OpenAIResponsesModel
from procore_harness.procore import (
    AuthError,
    ProcoreAPIError,
    ProcoreClient,
    TaskItems,
    TaskParseError,
    TokenProvider,
)
from procore_harness.procore.tasks import TaskItem
from procore_harness.tools import Dispatcher, WriteFailedError

EXIT_DONE = 0
EXIT_ERROR = 1
EXIT_REFUSED = 2
EXIT_DECLINED = 3
EXIT_INTERRUPTED = 130
HTTP_TIMEOUT_SECONDS = 30.0

_EXIT_OF = {
    Outcome.DONE: EXIT_DONE,
    Outcome.ERROR: EXIT_ERROR,
    Outcome.REFUSED: EXIT_REFUSED,
    Outcome.DECLINED: EXIT_DECLINED,
}


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse would exit 2, which here means "refused by a guardrail".
        raise _UsageError(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="procore-harness",
        description="Open and close Procore Tasks in the Developer Sandbox with an AI agent.",
        epilog=(
            "Also: procore-harness demo [--project-id N] [--yes] opens and closes a marked task, "
            "then shows both guardrails refusing (see: procore-harness demo --help).\n"
            "Exit codes: 0 done (the run ended normally, not necessarily that the write "
            "happened), 2 refused by a guardrail, 3 declined at approval, 1 error, "
            "130 interrupted. "
            "2 means the request contains a guardrail word and no write was completed."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("request", help="what you want done, in plain words")
    parser.add_argument(
        "--project-id",
        help="Procore project id (default: PROCORE_PROJECT_ID, which is then optional)",
    )
    parser.add_argument("--yes", action="store_true", help="approve every write without asking")
    parser.add_argument(
        "--dry-run", action="store_true", help="print the planned calls; send no write"
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    interactive: bool | None = None,
    http: httpx.Client | None = None,
    model: Model | None = None,
) -> int:
    """Run one request and return the exit code."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    if interactive is None:
        # The plan and the y/N question go to stdout, so a person can only answer after seeing
        # them when both streams are a terminal.
        interactive = stdin.isatty() and stdout.isatty()
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["demo"]:
        return _demo(argv[1:], env, stdin, stdout, stderr, interactive, http, model)
    try:
        args = _build_parser().parse_args(argv)
    except _UsageError as exc:
        print(f"procore-harness: {exc}", file=stderr)
        return EXIT_ERROR
    except SystemExit as exc:  # --help
        return int(exc.code or 0)

    request: str = args.request
    blocked = blocked_actions(request)
    try:
        settings = load_settings(env, project_id=args.project_id)
        project_id = _project_id(args.project_id, settings)
        if model is None:
            model = OpenAIResponsesModel(OpenAI(api_key=_openai_api_key(env)), settings.model)
    except (ConfigError, ValueError) as exc:
        print(f"procore-harness: {exc}", file=stderr)
        return EXIT_ERROR
    for action in sorted(blocked, key=lambda a: a.value):
        print(f"Guardrail: {action.value} is blocked for this request.", file=stdout)

    own_http = http is None
    client = http or httpx.Client(timeout=HTTP_TIMEOUT_SECONDS)
    opened: list[TaskItem] = []
    closed_ids: list[int] = []
    code = EXIT_ERROR
    try:
        procore = ProcoreClient(
            settings,
            client,
            TokenProvider(settings, client),
            notify=lambda message: print(message, file=stderr),
        )
        dispatcher = Dispatcher(
            TaskItems(procore, project_id),
            project_id,
            blocked=blocked,
            approver=ConsoleApprover(stdin, stdout, interactive=interactive, assume_yes=args.yes),
            dry_run=args.dry_run,
            out=stdout,
            opened=opened,
            closed_ids=closed_ids,
        )
        ask_reply = None
        if interactive and not args.yes:
            ask_reply = _reply_prompt(stdin, stdout)
        result = run_agent(model, request, dispatcher, blocked, stdout, ask_reply=ask_reply)
        print(result.message, file=stdout)
        code = _EXIT_OF[result.outcome]
    except (AuthError, ProcoreAPIError, TaskParseError, WriteFailedError, httpx.HTTPError) as exc:
        print(f"procore-harness: error: {printable(str(exc))}", file=stderr)
    except Exception as exc:  # the model provider raises its own error types
        print(f"procore-harness: error: {type(exc).__name__}: {printable(str(exc))}", file=stderr)
    except KeyboardInterrupt:
        print("procore-harness: interrupted.", file=stderr)
        code = EXIT_INTERRUPTED
    finally:
        if own_http:
            client.close()
        # On every exit path, say what was actually written: this comes from the dispatcher's
        # records, never from the model's narration or an assumption.
        print(_writes_line(opened, closed_ids), file=stdout)
    return code


def _writes_line(opened: list[TaskItem], closed_ids: list[int]) -> str:
    opened_ids = ", ".join(str(t.id) for t in opened)
    closed = ", ".join(str(i) for i in closed_ids)
    return f"Procore writes completed this run: opened [{opened_ids}], closed [{closed}]."


def _reply_prompt(stdin: TextIO, stdout: TextIO) -> Callable[[], str]:
    """Read one line from the person; an empty line or end of input is an empty reply."""

    def ask() -> str:
        print("Your reply (empty to finish): ", end="", file=stdout, flush=True)
        discard_pending_input(stdin)  # keys typed before the question was shown are not a reply
        return stdin.readline().strip()

    return ask


def _project_id(flag: str | None, settings: Settings) -> str:
    project_id = (flag if flag is not None else settings.project_id).strip()
    if not project_id.isascii() or not project_id.isdigit():
        raise ValueError("--project-id must be a number.")
    return project_id


def _openai_api_key(env: Mapping[str, str] | None) -> str:
    if env is None:
        env = {
            **{k: v for k, v in dotenv_values(Path(".env")).items() if v is not None},
            **os.environ,
        }
    key = env.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise ConfigError("OPENAI_API_KEY is required but missing or empty.")
    return key


def _demo(
    argv: list[str],
    env: Mapping[str, str] | None,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    interactive: bool,
    http: httpx.Client | None,
    model: Model | None,
) -> int:
    """`procore-harness demo [--project-id N] [--yes]`: the four-step walkthrough."""
    parser = _Parser(
        prog="procore-harness demo",
        description="Open and close a marked task, then show both guardrails refusing.",
    )
    parser.add_argument(
        "--project-id",
        help="Procore project id (default: PROCORE_PROJECT_ID, which is then optional)",
    )
    parser.add_argument("--yes", action="store_true", help="approve every write without asking")
    try:
        args = parser.parse_args(argv)
    except _UsageError as exc:
        print(f"procore-harness demo: {exc}", file=stderr)
        return EXIT_ERROR
    except SystemExit as exc:  # --help
        return int(exc.code or 0)
    try:
        settings = load_settings(env, project_id=args.project_id)
        project_id = _project_id(args.project_id, settings)
        if model is None:
            model = OpenAIResponsesModel(OpenAI(api_key=_openai_api_key(env)), settings.model)
    except (ConfigError, ValueError) as exc:
        print(f"procore-harness demo: {exc}", file=stderr)
        return EXIT_ERROR
    own_http = http is None
    client = http or httpx.Client(timeout=HTTP_TIMEOUT_SECONDS)
    try:
        approver = ConsoleApprover(stdin, stdout, interactive=interactive, assume_yes=args.yes)
        return run_demo(settings, project_id, client, model, approver, stdout)
    except KeyboardInterrupt:
        print("procore-harness demo: interrupted.", file=stderr)
        return EXIT_INTERRUPTED
    finally:
        if own_http:
            client.close()
