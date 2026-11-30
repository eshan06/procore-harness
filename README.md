# procore-harness

An agent harness that lets an AI agent open and close tickets in Procore.
It runs against Procore's Developer Sandbox only.

## Setup

1. Install [uv](https://docs.astral.sh/uv/).
2. Run `uv sync`.
3. Copy `.env.example` to `.env` and fill in your sandbox credentials.

## Run

```
uv run procore-harness "<request>" [--project-id N] [--yes] [--dry-run]
```

The agent can find, open, and close Tasks, and nothing else.
Anything else gets the fixed reply "I can only find, open, and close Procore Tasks." with no tool calls.
Set `OPENAI_API_KEY` in `.env`; `PROCORE_HARNESS_MODEL` picks the model.
Before every open and close, the exact planned call is shown and you answer y/N; the default is No, and a non-interactive run without `--yes` counts as No.
If the agent ends its reply with a question, an interactive run (a terminal, no `--yes`) prompts for your answer and continues the same run; an empty line ends it.
Your reply goes through the `nga` and `mynga` guardrails too, and a block stays for the rest of the run.
Replies count toward the same 8-turn cap; with `--yes` or without a terminal there is no prompt.
`--dry-run` prints the planned calls and sends no write.
Exit codes: 0 done, 2 refused by a guardrail, 3 declined at approval, 1 error.

## Run the demo

One command opens a marked task, closes it by the id open returned, then sends an `nga` request and a `mynga` request and shows both refusals with zero Procore write calls.
It needs these in `.env` (see `.env.example`):

- `PROCORE_CLIENT_ID`, `PROCORE_CLIENT_SECRET`, `PROCORE_COMPANY_ID`, `PROCORE_PROJECT_ID`
- `PROCORE_API_BASE=https://sandbox.procore.com` and `PROCORE_AUTH_BASE=https://login-sandbox.procore.com`
- `OPENAI_API_KEY`, and optionally `PROCORE_HARNESS_MODEL`

From the repository root:

```
uv sync
uv run procore-harness demo
```

You approve the open and the close with y/N; add `--yes` to approve both without asking.
The demo's task is titled `[procore-harness demo <run id>] ...` and is closed by id, never searched for, because Procore's search lags behind creates.
If the close step fails, the demo still closes every task it opened, by id, before it exits.
Step 2 fails if the agent searches instead of closing by id.
It exits 0 only when all four steps behaved as expected, and otherwise names the failing step.
CI runs the same demo offline against fakes.

## Develop

- Tests: `uv run pytest`
- Lint: `uv run ruff check .`
- Format: `uv run ruff format .`
- Type check: `uv run mypy src tests`

## Live sandbox test

One test opens, finds, and closes a Task Item in the Developer Sandbox to confirm the real API accepts what the adapter sends.
It needs a populated `.env` in the repository root, and it is skipped by plain `uv run pytest` and in CI.
Run it by hand with:

```
uv sync && uv run pytest -m live -v
```

Each run titles its task `[procore-harness live <run id>]`, prints the created task's id, and closes it at the end, because the harness has no delete tool.
It closes the task even when an assertion fails, and the next run first closes any marked tasks an earlier run left open.
If the close fails, the failure shows the HTTP status and response body.

See `AGENTS.md` for how the harness works and the rules it follows.
