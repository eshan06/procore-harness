# procore-harness

An agent harness that lets an AI agent open and close tickets in Procore.
It runs against Procore's Developer Sandbox only.

## Setup

1. Install [uv](https://docs.astral.sh/uv/).
2. Run `uv sync`.
3. Copy `.env.example` to `.env` and fill in your sandbox credentials.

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
