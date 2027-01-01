# Test bench

The bench runs different research tools on the same questions, with the same model and time
limit, then scores them the same way. Interrupted work continues when you repeat a command.

## Set up

You need [uv](https://docs.astral.sh/uv/) on Linux, macOS or Windows with WSL. These commands
download the [DRACO dataset](https://huggingface.co/datasets/perplexity-ai/draco) and pick the
fixed 20-task development set:

```bash
uv sync
curl -L -o test.jsonl https://huggingface.co/datasets/perplexity-ai/draco/resolve/main/test.jsonl
uv run claimbound-bench devset test.jsonl bench/data/draco-dev.jsonl
```

`bench/tasks/questions.jsonl` holds eight questions of our own. They have no scoring criteria,
so use them for the link check and the hand check.

## Run the two baseline tools

This runs GPT Researcher and BeHive on our own questions, with the same model and time limit. It
needs Docker, and works on a Linux server or in WSL.

```bash
bash bench/baseline.sh setup    # asks for a provider address, key and model
bash bench/baseline.sh run 1    # one question; raise the number for more
```

Your key is saved in `~/.config/claimbound/bench.env`, outside this folder. Ports are open only to
your own computer. To use the DRACO tasks, pass `--tasks bench/data/draco-dev.jsonl` to
`claimbound-bench run`, as the script does with our own questions.

We change BeHive 0.9.0 in three ways:

- We create database counters that its PostgreSQL setup leaves out. Without them it saves no pages.
- We leave out its tools for disguising the crawler, and block the relay and archive sites it uses
  to get around blocks. This may lower its score, so say so when publishing results.
- We raise its model timeout from 25 to 180 seconds, because free models can be slow.

BeHive also uses several search services of its own. GPT Researcher uses only SearXNG here.

**Tested so far:** both tools finished a question using a stand-in model, search service and web
pages. Neither has been run with a real model yet, so there are no scores.

## Score it

```bash
export CLAIMBOUND_JUDGE_KEY=...
uv run claimbound-bench grade --tasks bench/data/draco-dev.jsonl \
  --results bench/results/gpt-researcher --judge JUDGE_MODEL_ID --per-day 1000

uv run claimbound-bench links  --results bench/results/gpt-researcher
uv run claimbound-bench sample --results bench/results/gpt-researcher
uv run claimbound-bench tally  --results bench/results/gpt-researcher
uv run claimbound-bench compare bench/results/claimbound bench/results/gpt-researcher
```

`grade` scores every report twice by default, which shows how far the judge disagrees with
itself. `compare` calls a difference clear only when its 95% interval excludes zero.

## Add a tool

An adapter is any program that takes two file paths. It reads `question`, `model` and
`max_seconds` from the first, and writes `{"report": "..."}` to the second.

## Limits to know about

- We wrote our own judge prompt, so scores can't be compared with published DRACO scores.
- A failed or late run scores zero.
- A link counts as missing only when its site doesn't exist or answers 404 or 410. Sites that
  refuse automated visits are "unknown".
- The hand check covers sentences that contain a link. It misses tools that cite only through
  numbered references, so check those reports directly.
- Time is measured for every tool. Spending is not yet measured the same way for all of them.
