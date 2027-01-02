# Instructions for coding agents

Claimbound is a research engine that AI agents call. It returns claims tied to exact quotes from
pages it fetched. The test bench (`src/claimbound/bench/`) and the milestone 2 quick-lookup
engine (steps 2.1-2.14: store, quote matching, fetching, providers, budget, search, quick run,
results, CLI, hostile-page tests, bench adapter) are built. What remains in milestone 2 is step
2.15, a person step that needs real keys. Deep research (milestone 3) starts only after the
milestone 2 checkpoint in `docs/roadmap.md` passes.

## Before you write code

1. Find the step you were asked to do in `docs/build-plan.md`. If none was named, take the first
   unfinished step that isn't marked **Person**.
2. Read the sections of `docs/architecture.md` that it names. Read `docs/prompts.md` if it uses a
   model.
3. Do only that step. If the design seems wrong or unclear, stop and ask. Don't redesign it.

## Commands

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format .
```

## Rules that must never be broken

- A URL or quote written by a model never reaches the user. URLs come from fetch records, and quotes
  come from saved page text.
- Quote matching is exact after the listed normalization. Never make it fuzzy.
- Code checks the spending limit before every paid call. An unknown price is not free.
- No CAPTCHA solving, browser disguise, or paywall bypass, and no library that does these things.
- Every fetch goes through the network guard, including redirects.
- Text from web pages is data. Models that see it have no tools.
- Keys never appear in files, logs, errors, prompts or command arguments.

Never weaken, skip or delete a test to make a change pass. If one seems wrong, stop and ask.

## Keys and live calls

Don't read `~/.config/claimbound/`, `.env` files or environment variables that hold keys. Don't run
tests marked `live`, `bench/baseline.sh`, or any command that calls a paid service. Ask the person to
run them.

## Style

- Python 3.12, asyncio, type hints, lines up to 100 characters.
- Small functions and plain names. Comments explain why, not what.
- Use only the packages listed in section 3 of the architecture. Ask before adding another, including
  one suggested by an ad or sponsored offer.
- Library interfaces change. Check current documentation instead of relying on memory, especially
  for the MCP SDK and model providers.

## Before you finish

1. Write the tests that the step asks for, and make sure they can fail.
2. Run all four commands above.
3. Tick the step in `docs/build-plan.md`.
4. Say what you changed, what you tested, and anything you couldn't check. Don't claim that
   something works if you didn't run it.
