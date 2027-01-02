<p align="center">
  <img src="assets/banner.svg" alt="Claimbound: research for AI agents, with every claim tied to its source" width="100%">
</p>

<p align="center">
  <a href="https://github.com/sajalbhagatprofessional/Claimbound/actions/workflows/ci.yml"><img src="https://github.com/sajalbhagatprofessional/Claimbound/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache 2.0"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-blue" alt="Python 3.12 or later">
  <img src="https://img.shields.io/badge/status-early%20development-orange" alt="Status: early development">
</p>

Claimbound is an open-source research engine that AI agents call when they need evidence. The
agent sends a question with a limit on money and time. Claimbound does the searching and
reading, then returns claims with the exact quotes that support them.

> [!IMPORTANT]
> **Early development.** The [test bench](bench/README.md) and the quick-lookup engine
> (`claimbound ask`, one worker, exact quotes, spending limits) are built and tested. The
> quick lookup has not yet been proven with a real model: that check (50 questions, no
> invented links or quotes, hand-checked verdicts) is the next step, and deep research,
> the MCP connection and a public release come after it, one tested milestone at a time.

## Why it exists

Research agents write convincing reports, but checking them is slow. A link can be real while the
page behind it says something else. Claimbound is designed to keep the proof attached from the
moment a page is read, so an agent or a person can check any claim.

- **For any agent.** It will connect over the Model Context Protocol (MCP), and will also work
  from the command line and as a Python library.
- **Your models and keys.** Use OpenAI, Anthropic, OpenRouter, NVIDIA, Groq or a local model, and
  give different jobs to different models.
- **Your limits.** The same engine handles a quick lookup or an exhaustive search. It will stop
  before a call that could break your budget.
- **On your machine.** There is no Claimbound account or hosted service. Your keys go only to the
  providers you choose.

## What it will promise

| Enforced by code | Measured and published |
| --- | --- |
| Every cited page was really fetched | How often a quote truly supports its claim |
| Every quote appears word for word in the saved page | How complete the research is |
| Claims without a matching quote are labelled "unverified" | How results compare with other tools at the same budget |

No tool can guarantee the right-hand column, so we will publish our error rates, including where
other tools do better.

## How it will work

```mermaid
flowchart TB
    agent["Your AI agent"] <-->|"question, limits, evidence"| tools["MCP tools, command line, Python"]
    tools <--> controller
    subgraph engine["Claimbound, on your machine"]
        controller["Controller<br/>plans rounds, enforces limits"] --> workers["Workers<br/>search, read, pick out quotes"]
        workers --> checker["Checker<br/>matches quotes, judges support"]
        checker -->|"gaps and conflicts"| controller
        workers --> store[("Evidence store")]
        checker <--> store
        controller <--> store
    end
    engine <--> plugins["Plug-ins: models, search, fetching, extraction, checking"]
```

The [architecture](docs/architecture.md) is the full design. The [build plan](docs/build-plan.md)
splits it into small steps, each with its test.

## Try it

You need Linux, macOS or Windows with WSL, plus [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/sajalbhagatprofessional/Claimbound.git
cd Claimbound
uv sync
uv run pytest
```

To run a quick lookup with your own model key:

```bash
uv run claimbound setup    # choose a provider, model and search; paste the key when asked
uv run claimbound doctor   # test the settings, key, model and search
uv run claimbound ask "What is the current stable Python version?"
```

Setup writes `~/.config/claimbound/config.toml` and saves the key in
`~/.config/claimbound/keys.env`, readable only by you. The key is never stored in the
database, logs or reports. Search can be a local [SearXNG](https://docs.searxng.org/)
(no key) or Tavily/Exa with their own key.

The bench runs different research tools on the same questions and scores them the same way.
The [test bench guide](bench/README.md) shows how to test a research tool with your own keys.

## Roadmap

- [ ] **1. Test bench.** Built. Baseline scores for other tools come next.
- [ ] **2. Truthful quick lookup.** Built; the real-model proof comes next. One worker,
  real pages and exact quotes.
- [ ] **3. Deep research.** Parallel workers, gap tracking, spending limits and recovery.
- [ ] **4. Agent connection.** MCP tools, draft checking and a skill for agents.
- [ ] **5. Release 0.1.** One-command install and published results.

The [full roadmap](docs/roadmap.md) says how each stage is judged and what would change the plan.

## Contributing

Early help is welcome, especially with adapters for other research tools, test questions and
hostile web pages that might fool the engine. Start with the [contributing guide](CONTRIBUTING.md).
Please report security problems [privately](SECURITY.md).

## License

[Apache License 2.0](LICENSE)
