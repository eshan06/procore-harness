# procore-harness agent instructions

## What this project is

procore-harness is a Python agent harness that lets an AI agent open and close tickets in Procore, the construction project management software our client companies use.
The scope is deliberately small: the agent can find, open, and close tickets, and nothing else.
It runs only against Procore's Developer Sandbox, never a real company's account.
Ticket type: Procore Tasks only; RFIs are out of scope.

## Stack and commands

- Python 3.12+, managed with uv. Never call pip directly; the lockfile is `uv.lock`.
- Install: `uv sync`. Run: `uv run procore-harness`.
- Tests: `uv run pytest`. Tests live in `tests/`.
- Lint and format: `uv run ruff check .` and `uv run ruff format .`.
- Type check: `uv run mypy src tests` (strict mode).
- Source lives in `src/procore_harness/`.
- CI (`.github/workflows/ci.yml`) runs lint, the format check, mypy, and pytest on every push to main and every pull request.
  Keep it in sync with the commands above.
- Pin every GitHub Action to a full commit SHA with a version comment; Dependabot updates the pins weekly.
  Never use a moving tag like `@v10`: some actions do not publish one, and tags can be moved.

## Guardrails

These are enforced in code, never only in a prompt.

- If the request contains the word "nga", the harness refuses to open a ticket; the open call never reaches Procore.
- If the request contains the word "mynga", the harness refuses to close a ticket; the close call never reaches Procore.
- A guardrail word counts only when it stands alone: whitespace or the start or end of the request on both sides, any capitalization, optionally followed by one `.` `,` `!` or `?`, after invisible characters are removed.
  `nga_1`, `nga-1`, `nga's`, `nga2`, and `engage` never block, and `mynga` never triggers the open block.
- Guardrails check the person's request text and any follow-up replies in the same run, and a block never lifts within a run; only the blocked action is skipped, and find and the other action still run.
- No flag, setting, approval, or prompt can lift a guardrail block.
- Every guardrail has a test proving the blocked call never reaches Procore.

## Procore API notes

- Every request needs the `Procore-Company-Id` header plus an OAuth bearer token.
- Creating a Task needs a status (e.g. initiated), even though Procore's docs don't mark it required.
- Procore's Task search lags behind creates: a find right after creating a Task can return nothing for up to about a minute, so close a Task using the id returned when it was opened, not by searching again.
- Tell the model plainly that close_ticket reads the task by id automatically and that this is not a search; otherwise it may refuse to close a task by id when told not to search.
- Open is a POST; close is a PATCH that sends only the field that closes the ticket.
  Tasks, punch items, and observations close with `status: "closed"`.
  RFIs close with `PATCH /rest/v1.0/projects/{project_id}/rfis/{id}` and `{"rfi": {"accepted": true}}` (reopen with `accepted: false`), because the RFI update body has no status field.
- The Tasks tool is the Task Items API (`/rest/v1.0/task_items`); `/rest/v1.0/tasks` is the legacy Schedule tool, and the sandbox seed data has Schedule tasks, not Task Items.
- The project ID goes in a different place per tool: the URL path for RFIs, the query string for Tasks, and the request body for punch items and observations.
- The Tasks update endpoint is documented as multipart form data, not JSON.
- Close a Task with the multipart field task_item[status]; a task_item form part holding a JSON string is rejected with 400 "Task item must be an object".
- Closing a Task needs Admin on Tasks, or "Close Assigned Tasks" plus being the assignee.
- Closing an RFI needs Admin on the RFIs tool, or "Act as RFI Manager" plus being that RFI's manager or creator; the creator path applies to Standard users only.
- Client Credentials (DMSA) needs an app version with both User Level Authentication and Service Account Authentication.
- Rate limits are an hourly cap and a 10-second spike cap; on HTTP 429 wait until `X-Rate-Limit-Reset`, and on 503 honor `Retry-After`.
- Reference: https://developers.procore.com/reference/rest

## Rules

- Never commit secrets. Credentials live in `.env`; see `.env.example`.
- Never point the harness at production Procore.
- This repo is public: keep client and company data out of code, tests, fixtures, and commits.
- The agent gets no delete or general edit tools: only find, open, and close.

## Memory

When you discover a non-obvious gotcha, such as a Procore quirk or a setup trap, propose a one-line addition to this file.
Keep this file under about 150 lines, and move long how-tos into skills.
