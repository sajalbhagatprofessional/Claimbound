# Contributing

Thank you for helping. Claimbound is young, so small, focused changes are easiest to review.

## Good places to start

- An adapter that runs another research tool in the [test bench](bench/README.md)
- A test question with a clear way to tell a good answer from a bad one
- A web page that tries to mislead a research agent, for our safety tests

For a larger change, open an issue first so we can agree on the approach before you write it.

## Set up

You need Linux, macOS or Windows with WSL, plus [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format .
```

## Pull requests

- Keep each one to a single change, and explain why it's needed.
- Add a test that fails without your change.
- Tests must run without API keys or internet access.
- Changes to scoring must say how they affect earlier results.
- Ask in an issue before adding a dependency. This tool handles people's API keys, so each package
  needs a good reason.
- You may use AI tools. [AGENTS.md](AGENTS.md) has instructions for them. You are responsible for
  understanding and testing what you submit.

Code that solves CAPTCHAs, disguises the crawler or bypasses paywalls won't be accepted.

Contributions are licensed under the [Apache License 2.0](LICENSE). Please follow the
[code of conduct](CODE_OF_CONDUCT.md).
