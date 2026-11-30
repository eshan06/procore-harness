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
For anything else, the agent is instructed to reply "I can only find, open, and close Procore Tasks." and call no tool.
That reply is an instruction to the model, not something the code enforces; the code enforces only the tool list, the guardrails, the write cap, and the approval.
Set `OPENAI_API_KEY` in `.env`; `PROCORE_HARNESS_MODEL` picks the model.
`--project-id N` replaces `PROCORE_PROJECT_ID`, which is then optional.
`procore-harness demo` runs the demo described below.

### Guardrails: `nga` and `mynga`

- If your request contains the word `nga`, the harness refuses to open a ticket.
- If your request contains the word `mynga`, the harness refuses to close a ticket.
- The word must stand alone: spaces or the start or end of the text on both sides, any capitalization, and at most one `.` `,` `!` or `?` after it.
  So `nga_1`, `nga-1`, `nga's`, and `engage` do not block, and `mynga` never blocks an open.
- Control and invisible characters are removed first, so one typed next to the word does not hide it.
- Only the blocked action is skipped; find and the other action still run.
- The check is in code, and no flag or prompt can lift it.
  Your follow-up replies are checked too, and a block never lifts within a run.

### Approval, caps, and output

- Before every open and close, the exact planned call is shown and you answer y/N.
  The default is No.
  A run without `--yes` counts as No unless both stdin and stdout are a terminal, so you can only approve a plan you can see.
  Keys typed ahead of the question are discarded.
- A run sends at most 3 writes and takes at most 8 turns; replies to the agent's questions count toward the turn cap.
- If the agent ends its reply with a question, an interactive run (a terminal, no `--yes`) prompts for your answer and continues the same run; an empty line ends it.
  With `--yes` or without a terminal there is no prompt.
- Lines that start with `agent> ` are the model's own words, not the harness's.
  Every run ends with a line such as `Procore writes completed this run: opened [904], closed [].`, built from the harness's records of what Procore accepted.
- A find shows the model at most 25 matches, and the model is told when there are more.
- `--dry-run` prints the planned calls and sends no write.
- When Procore asks the harness to slow down, it prints a one-line notice and waits.

### `--yes` and prompt injection

`--yes` approves every write without asking.
Ticket titles and other text from Procore are data the model reads, and the model is told never to follow them, but that is an instruction and not a lock.
With `--yes`, text in a ticket could steer the agent into up to 3 writes with nobody reviewing them.
The write cap and the `nga` and `mynga` guardrails still apply.
Use `--yes` only when you trust the tickets in the project, or leave it off and read each plan.

### Exit codes

0 done, 2 refused by a guardrail, 3 declined at approval, 1 error, 130 interrupted (Ctrl-C).
Exit 0 means the run ended normally, not that the write you asked for happened: for example, asking to close a task that does not exist exits 0.
Read the final `Procore writes completed` line to see what was written.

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
