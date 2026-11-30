# procore-harness agent instructions

## What this project is

procore-harness is a Python agent harness that lets an AI agent open and close tickets in Procore, the construction project management software our client companies use.
The scope is deliberately small: the agent can find, open, and close tickets, and nothing else.
It runs only against Procore's Developer Sandbox, never a real company's account.
Open decision: which Procore ticket type to support first (Tasks or RFIs).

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

- If the request contains the whole word "nga" (any capitalization), the harness refuses to open a ticket and never calls Procore.
- If the request contains the whole word "mynga" (any capitalization), the harness refuses to close a ticket and never calls Procore.
- Match whole words only: "engage" must not trigger a block, and "mynga" must not trigger the open block.
- Every guardrail has a test proving the blocked call never reaches Procore.

## Procore API notes

- Every request needs the `Procore-Company-Id` header plus an OAuth bearer token.
- Open is a POST; close is a PATCH that sends only the field that closes the ticket.
  Tasks, punch items, and observations close with `status: "closed"`.
  RFIs close with `accepted: true` (and reopen with `accepted: false`), because the RFI update body has no status field.
- The project ID goes in a different place per tool: the URL path for RFIs, the query string for Tasks, and the request body for punch items and observations.
- The Tasks update endpoint is documented as multipart form data, not JSON.
- Closing an RFI needs Admin on the RFIs tool, or "Act as RFI Manager" plus being that RFI's manager or creator.
- Rate limits are an hourly cap and a 10-second spike cap; back off on HTTP 429.
- Reference: https://developers.procore.com/reference/rest

## Rules

- Never commit secrets. Credentials live in `.env`; see `.env.example`.
- Never point the harness at production Procore.
- This repo is public: keep client and company data out of code, tests, fixtures, and commits.
- The agent gets no delete or general edit tools: only find, open, and close.

## Memory

When you discover a non-obvious gotcha, such as a Procore quirk or a setup trap, propose a one-line addition to this file.
Keep this file under about 150 lines, and move long how-tos into skills.
