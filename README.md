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

See `AGENTS.md` for how the harness works and the rules it follows.
