# Claimbound architecture

This is the complete design for building Claimbound. It assumes no other context. See also:

- [Build plan](build-plan.md): the work in small steps, each with its test
- [Prompts](prompts.md): first drafts of every model prompt and reply format
- [Roadmap](roadmap.md): releases, success measures and reasons to change course

Only the [test bench](../bench/README.md) exists so far. Numbers marked _starting value_ are
guesses to tune with the bench. Everything else is a decision, with reasons in
[section 16](#16-decisions-and-reasons).

## 1. What we are building

Claimbound is a research engine that AI agents call. An agent sends a question with a limit on
money and time. Claimbound searches, reads and checks, then returns claims with the exact quotes
that support them. The agent spends its own tokens on judgment.

It runs on the user's machine with the user's own provider keys. It connects through the Model
Context Protocol (MCP), a command line and a Python library.

When limits force a choice, depth comes first, then speed, then prose. Truth is never traded: a
tight limit gives fewer verified claims, never a lower standard.

**Enforced by code**

1. Every cited page was fetched in this run. If saved copies are reused later, the date is shown.
2. Every quote appears in the saved text of that page.
3. A claim is "supported" only if at least one such quote passed the checker.
4. No paid call starts if its worst-case cost would pass the spending limit.
5. No model ever writes a URL that reaches the user. Code adds URLs from fetch records.

**Measured and published, never guaranteed**

- how often a quote really supports its claim
- how complete the research is
- how results compare with other tools at the same budget

**Not in version 1:** logged-in pages, a hosted service, a web interface, reusing sources between
runs, and charts.

## 2. The main idea

Models never run the show and never choose tools. Each model call is a small, separate job: a
short prompt goes in and JSON matching a schema comes out. Ordinary code decides what happens next.

This has four benefits. Weak and free models can take part, because they don't need tool calling.
Contexts stay small, because nothing accumulates in a conversation. A stopped run can continue,
because every result is saved. A hostile page can't do much, because the model reading it has no
tools.

```mermaid
flowchart TB
    agent["AI agent"] <--> front["Front ends: MCP server, command line, Python"]
    front <--> store[("Evidence store: SQLite and saved pages")]
    front -->|"starts"| runner
    subgraph runner["Runner: one background process per run"]
        controller["Controller: rounds, gaps, stopping"] --> jobs["Jobs: plan, search, fetch, read, check, review, write"]
        jobs --> budget["Budget and provider queues"]
    end
    runner <--> store
    budget --> outside["Models, search services, web pages"]
```

- **Front ends** only read and write the store. They hold no research logic.
- **The runner** is a separate process, because an MCP server stops when its client closes.
- **The store** is the only shared state. Processes never talk to each other directly.

## 3. Code layout

```text
src/claimbound/
  types.py         shared dataclasses and enums; imports nothing else from the package
  errors.py        the error types in section 9
  config.py        reads config.toml and environment variables
  store/           schema.sql, database access, saved page files
  budget.py        reserve, settle and release
  providers/       base.py, openai_format.py, anthropic.py, router.py, structured.py
  search/          base.py, searxng.py, tavily.py, exa.py
  fetch/           base.py, http.py, robots.py, netguard.py
  extract/         base.py, html.py, pdf.py, text.py
  evidence/        quotes.py, checker.py, independence.py, merge.py
  engine/          runner.py, controller.py, jobs.py, prompts/
  results.py       builds the evidence package
  report.py        optional report and check_draft
  api.py           the functions that every front end calls
  cli.py           command line
  mcp_server.py    MCP tools
  skill/SKILL.md   teaches agents how to use the tools
  bench/           exists already; the engine must never import it
```

Dependencies point one way: front ends → `api` → `engine` → everything else → `types`. Plug-ins
never import the engine or the store.

**Required packages:** `httpx`, `trafilatura`, `protego` (robots.txt), `pypdf`, `tldextract` and
`mcp`. **Optional extras:** `playwright` for pages that need a browser, and `litellm` for more
providers. SQLite comes with Python. Use asyncio throughout, and run slow parsing in worker
processes with a time limit.

## 4. The store

One SQLite database holds all runs. Page text lives in files named by its SHA-256 hash. The
default folder is `~/.local/share/claimbound/`, and `CLAIMBOUND_HOME` changes it. Create it so
only the user can read it.

Use WAL mode, `foreign_keys=ON`, a 10-second busy timeout and short transactions. Never hold a
transaction open during a network call. Times are UTC ISO 8601 strings. Money is stored as whole
micro-dollars (`1_000_000` is $1), so there are no rounding errors.

```sql
CREATE TABLE runs (
  id TEXT PRIMARY KEY,                -- "run_" plus 16 random hex characters
  request_key TEXT UNIQUE,            -- from the caller, so a repeated call finds this run
  question TEXT NOT NULL,
  request_json TEXT NOT NULL,         -- the validated request, never changed
  config_json TEXT NOT NULL,          -- models and settings used; never keys
  status TEXT NOT NULL CHECK (status IN
    ('awaiting_approval','queued','running','paused','done','failed','cancelled')),
  stop_reason TEXT,
  kind TEXT,                          -- lookup, compare, list or open; set by the plan
  depth TEXT,                         -- set by the plan when the request says auto
  round INTEGER NOT NULL DEFAULT 0,
  limit_micros INTEGER NOT NULL,
  limit_seconds INTEGER NOT NULL,
  limit_requests INTEGER,             -- empty means no limit
  active_seconds REAL NOT NULL DEFAULT 0, -- running time, excluding pauses
  created_at TEXT NOT NULL,
  finished_at TEXT,
  runner_id TEXT,                     -- which process owns the run
  lease_until TEXT                    -- the owner must renew this
);

CREATE TABLE subquestions (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  importance INTEGER NOT NULL CHECK (importance BETWEEN 1 AND 3), -- 3 is essential
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','partial','answered','dropped')),
  added_in_round INTEGER NOT NULL,
  UNIQUE (run_id, text)
);

CREATE TABLE jobs (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK (kind IN ('plan','search','fetch','read','check','review','write','draft')),
  key TEXT NOT NULL,                  -- same work, same key, so it is never queued twice
  input_json TEXT NOT NULL,
  result_json TEXT,                   -- for plan, review, write and draft jobs
  status TEXT NOT NULL DEFAULT 'ready' CHECK (status IN ('ready','running','done','failed')),
  attempts INTEGER NOT NULL DEFAULT 0,
  not_before TEXT,
  error TEXT,
  UNIQUE (run_id, kind, key)
);
CREATE INDEX jobs_next ON jobs(run_id, status, kind, id);

CREATE TABLE searches (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  subquestion_id INTEGER NOT NULL REFERENCES subquestions(id) ON DELETE CASCADE,
  service TEXT NOT NULL,
  query TEXT NOT NULL,
  results_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE sources (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  url TEXT NOT NULL,                  -- cleaned address that was requested
  final_url TEXT,                     -- address after redirects; this one is cited
  status TEXT NOT NULL CHECK (status IN ('ok','blocked','robots','failed','unsupported')),
  http_status INTEGER,
  detail TEXT,
  title TEXT,
  published_at TEXT,
  fetched_at TEXT NOT NULL,
  text_sha256 TEXT,                   -- name of the saved text file
  site TEXT NOT NULL,                 -- registered domain, such as example.co.uk
  user_generated INTEGER NOT NULL DEFAULT 0,
  canonical_url TEXT,                 -- the page's own statement of its main address
  copy_group INTEGER,                 -- pages with nearly the same text share a number
  UNIQUE (run_id, url)
);

CREATE TABLE claims (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  subquestion_id INTEGER NOT NULL REFERENCES subquestions(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  item TEXT,                          -- the thing described, for "list every X" questions
  verdict TEXT NOT NULL DEFAULT 'unverified'
    CHECK (verdict IN ('supported','disputed','unverified')),
  merged_into INTEGER REFERENCES claims(id)
);

CREATE TABLE evidence (
  id INTEGER PRIMARY KEY,
  claim_id INTEGER NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  quote TEXT NOT NULL,                -- copied from the saved page, not from the model
  start INTEGER NOT NULL,             -- character positions in the saved text
  end INTEGER NOT NULL,
  judgment TEXT NOT NULL DEFAULT 'pending'
    CHECK (judgment IN ('pending','supports','contradicts','unrelated','not_sure')),
  reason TEXT,
  checker TEXT,                       -- model and prompt version
  UNIQUE (claim_id, source_id, start, end)
);

CREATE TABLE conflicts (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  claim_a INTEGER NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  claim_b INTEGER NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  about TEXT NOT NULL,
  confirmed INTEGER NOT NULL DEFAULT 0, -- 1 once the checker agrees
  CHECK (claim_a < claim_b),
  UNIQUE (run_id, claim_a, claim_b)
);

CREATE TABLE spending (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  service TEXT NOT NULL,
  model TEXT,
  reserved_micros INTEGER NOT NULL,
  actual_micros INTEGER,              -- empty until the cost is known
  input_tokens INTEGER,
  output_tokens INTEGER,
  state TEXT NOT NULL CHECK (state IN ('reserved','settled','released','unknown')),
  created_at TEXT NOT NULL
);

CREATE TABLE quotas (                  -- shared by every run on this machine
  account TEXT NOT NULL,               -- a setup name from config, never a key
  window_start TEXT NOT NULL,
  window_seconds INTEGER NOT NULL,     -- 60 or 86400
  requests INTEGER NOT NULL DEFAULT 0,
  blocked_until TEXT,
  PRIMARY KEY (account, window_seconds, window_start)
);

CREATE TABLE events (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  at TEXT NOT NULL,
  kind TEXT NOT NULL,
  data_json TEXT NOT NULL              -- never keys or full prompts
);
```

Every model and search request gets a row in `spending`, even when it is free. `max_requests` counts
the model rows. Gaps aren't stored: build them from unanswered sub-questions, unread sources,
unconfirmed conflicts, failed jobs and the stopping reason.

Store the schema version in `PRAGMA user_version` and apply numbered upgrade scripts in order.

## 5. Life of a run

1. `start` checks the request, saves it, and starts the runner unless the caller wants to approve
   the plan first.
2. The runner claims the run with a 60-second lease and renews it every 15 seconds. Only the lease
   holder may write results.
3. The controller queues jobs. Each finished job saves its result and the jobs that follow from it
   in **one transaction**. That rule is what makes recovery safe.
4. When a stopping rule applies, the controller finishes pending checks, builds the result, and
   marks the run `done`.

**Recovery.** If a lease has expired, any front end that touches the run starts a new runner. The
new runner returns `running` jobs to `ready` and continues. A job may therefore run twice, but its
unique key and the unique rules in the tables stop duplicate results.

**Failure.** A temporary error retries up to three times, waiting longer each time. A failed job
never fails the run; it becomes a gap. A run fails only when no model or no search service works.

**Pausing.** A missing key or a used-up daily quota pauses the run with a reason. `adjust` resumes
it. Paused time doesn't count toward the limit.

**Starting the runner.** Run `python -m claimbound.engine.runner RUN_ID` with
`start_new_session=True`, or `CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS` on Windows. Send its
output to a log file, because anything printed to an MCP server's standard output breaks the
protocol. Keys pass through the environment, never through arguments.

## 6. How research proceeds

```text
plan: question -> kind of question, 1 to 8 sub-questions, first search queries

each round:
    for every open sub-question, up to the worker limit at once:
        search the planned queries
        rank results, skip pages already seen, take the best few
        fetch each page -> read it -> check each quote, without waiting for the others
    review: the planner sees sub-questions and short claims, then returns
        a status for each sub-question, conflicts, new sub-questions, next queries
    stop if any stopping rule applies
finish: last checks, merge duplicates, count sources, build the result
```

A **worker** is a limit on how many sub-questions move forward at once. It isn't a conversation.
Each job gets only what it needs:

| Job | Model role | What the model sees | What it returns |
| --- | --- | --- | --- |
| plan | planner | question, preferences, today's date | kind, sub-questions, queries |
| read | reader | question, one sub-question, one page section | claims with exact quotes |
| check | checker | up to 5 claims from one section, each with its quote and 500 characters either side | a judgment and short reason for each |
| review | planner | question, sub-questions, claims as one-line entries, past queries | statuses, conflicts, new work |
| write | writer | question, supported and disputed claims with evidence IDs | report with `[E12]` markers |

Search, fetch, ranking, merging and counting use no model. The question and preferences are read
from the store for every call, so they can't be lost along the way.

**Ranking results.** Combine the lists from each query by reciprocal rank fusion, with k = 60. Take
at most two pages per site per round. Then apply the caller's trusted and blocked sites.

**Reading.** Split text into sections of about 12,000 characters that overlap by 500 and prefer
paragraph breaks. Read only the sections that share the most words with the sub-question, up to the
limit below. Accept at most 5 claims per section.

**Depth** sets these limits, which are all starting values:

| Depth | Sub-questions | Workers | Rounds | Pages per sub-question, per round | Sections per page |
| --- | --- | --- | --- | --- | --- |
| quick | 1 | 1 | 1 | 3 | 2 |
| standard | up to 4 | 3 | 3 | 4 | 2 |
| deep | up to 8 | 4 | 6 | 6 | 3 |
| exhaustive | no fixed limit | as provider limits allow | until nothing new | 8 | 4 |

**Model requests are the real limit on free plans.** Each section needs one read and one check.
Quotes from one section are checked together in one call. At worst, that gives:

| Depth | Worst-case requests | On a plan with 50 a day | On a plan with 1,000 a day |
| --- | --- | --- | --- |
| quick | about 15 | 3 runs | 66 runs |
| standard | about 200 | doesn't fit | 5 runs |
| deep | about 1,750 | doesn't fit | doesn't fit in one day |

Most runs will use fewer, because answered sub-questions stop early. Before each round, the
controller compares the requests left with the round's worst case, and reads fewer pages per
sub-question if they don't fit. It always keeps 10 requests for finishing.

`auto` lets the plan job choose quick, standard or deep. It never chooses exhaustive.

**Stopping rules** are checked in code after every round:

1. The money, time or requests left have reached the finishing reserve.
2. Every sub-question of importance 2 or 3 is answered. The review's word isn't enough: "answered"
   also needs at least one supported claim.
3. Two rounds in a row each added less than 10% new supported claims. For "list" questions, count
   new items instead.
4. The round limit is reached, except in exhaustive runs.

Quick runs also stop as soon as the main answer has one supported claim.

**Conflicts.** When the review reports that two claims disagree, the checker judges each claim
against the other's quotes. If it confirms a contradiction, that is saved as evidence, which makes
the claim `disputed`. Code then queues one search aimed at the disagreement. Both sides stay in the
result. Claimbound never picks a winner silently.

## 7. Evidence and truth

### Matching a quote

The reader must copy a quote of 20 to 600 characters. Code then looks for it in the saved page:

1. Normalize both texts: apply Unicode NFKC, turn curly quotes and dashes into plain ones, remove
   soft hyphens and zero-width characters, and turn each run of whitespace into one space.
2. Find an exact, case-sensitive match. Don't use fuzzy matching or accept "..." as a wildcard.
3. Map the match back to positions in the original text, and store **that original text** as the
   quote. Normalization must keep a position map for this.

If there is no match, drop the quote and record an event. Never ask a model to repair it.

### Judging support

The checker uses a separate call and never sees the reader's reasoning. One call may cover up to
five
claims from the same page section. For each, it answers `supports`,
`contradicts`, `unrelated` or `not_sure`. An unreadable answer counts as `not_sure`.

Before asking, code compares numbers. If a number, date or percentage in the claim is missing from
the quote and its surroundings, the judgment is `not_sure` with no model call. Treat "1,200" and
"1200" as equal, and spelled-out numbers up to twelve as digits.

Code then sets the claim's verdict:

| Evidence | Verdict |
| --- | --- |
| At least one `supports` and no `contradicts` | `supported` |
| At least one of each | `disputed` |
| Anything else | `unverified` |

If possible, use different models for reading and checking. When they are the same, say so in the
receipt.

### Counting independent sources

Count groups, not pages. Two supporting pages belong to one group if they share a registered
domain, have the same canonical link, or have nearly the same text. Nearly the same means a Jaccard
similarity of at least 0.8 on five-word sequences (starting value). Use the domain list bundled with
`tldextract`, and turn off its download of a newer one.

Forums, social posts and comment pages are marked `user_generated`. If every supporting source is
user-generated, the result says so. One forum post must never look like consensus.

### Merging claims

Merge two claims automatically only if their normalized text is identical. The review may suggest
other merges between claims about the same sub-question. Code rejects a merge if the numbers
differ. Move the evidence to the remaining claim and have the checker judge it again there.

## 8. Limits and money

Every run has a money limit and a time limit. Defaults are $1 and 15 minutes (starting values). A
limit of $0 is allowed and means only free models and services can be used. A caller may also set
`max_requests`, which is the limit that matters most on free plans. It counts every model request,
including retries.

Before each paid call, in one `BEGIN IMMEDIATE` transaction:

1. Work out the worst case: the prompt's UTF-8 byte count as the token count, plus the output limit,
   at the provider's highest applicable price. Bytes overestimate tokens, which is safe here.
2. Add settled, reserved and unknown spending for the run. If the new call would pass the limit,
   don't send it.
3. Otherwise save the reservation, commit, and then send.

After the call, settle with the real usage. If the provider reports no usage, or the process dies
mid-call, mark it `unknown` and count the full reservation. Every retry is a new reservation.

- **Unknown price:** refuse the model unless the user sets its price or marks it free. Never assume
  that a missing price means free.
- **Hidden thinking:** always send the provider's cap for total output, including reasoning. If a
  provider has no such cap, don't use that model in a run with a money limit above $0.
- **Finishing reserve:** keep 15% of money and time for final checks and results (starting value).
- **Time:** every network call's timeout is the smaller of its normal value and the time left.

## 9. Models and providers

```python
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ModelRequest:
    system: str
    user: str
    schema: dict  # JSON Schema for the reply
    max_output_tokens: int
    timeout_seconds: float


@dataclass(frozen=True)
class ModelReply:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    cost_micros: int | None  # only when the provider reports it
    served_model: str  # the model the provider says it used


class ModelProvider(Protocol):
    async def complete(self, model: str, request: ModelRequest) -> ModelReply: ...
```

Write two adapters: the OpenAI chat format, which also covers OpenRouter, NVIDIA, Groq, Ollama and
most local servers, and Anthropic's own format. Look up each provider's current documentation when
writing them, because fields and limits change.

**Errors.** Adapters raise only these types, and the engine handles only these types:

| Error | Meaning | Response |
| --- | --- | --- |
| `RateLimited(retry_after)` | too many requests just now | wait, or use the next model |
| `QuotaExhausted(resets_at)` | daily or paid quota is gone | use the next model; pause if none is left |
| `TemporaryFailure` | timeout, dropped connection or server error | retry, at most three times |
| `BadKey` | key refused | stop using that account and tell the user |
| `ModelUnavailable` | model removed or not allowed | use the next model |
| `RequestRejected` | too long, or refused by the provider | don't repeat it unchanged |

**Roles.** The user gives an ordered list of models for `planner`, `reader`, `checker` and `writer`.
One model can fill every role. The router takes the first model that is available and affordable. It
records every switch in the receipt.

**Quotas.** Each account has limits per minute and per day, plus a limit on calls at once. Count a
request in `quotas` before sending it, because failed requests may use quota too. All runs on the
machine share these counts.

**Getting valid JSON.** Try the strongest method the model supports: a JSON Schema, then JSON mode,
then plain instructions. Remove `<think>` sections and code fences, and take the first complete JSON
value. Check it against the schema. If it is invalid, ask once more with the error, then fail the
job. Remember which method worked for each model.

## 10. Search, fetch and extract

```python
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str
    snippet: str
    published_at: str | None


class SearchService(Protocol):
    price_micros: int  # per request

    async def search(self, query: str, limit: int, language: str | None) -> list[SearchHit]: ...


@dataclass(frozen=True)
class FetchedPage:
    status: str  # ok, blocked, robots, failed or unsupported
    final_url: str
    http_status: int | None
    content_type: str | None
    body: bytes
    detail: str | None


class Fetcher(Protocol):
    async def fetch(self, url: str, timeout_seconds: float) -> FetchedPage: ...


@dataclass(frozen=True)
class ExtractedText:
    text: str
    title: str | None
    published_at: str | None
    canonical_url: str | None


class Extractor(Protocol):
    def accepts(self, content_type: str) -> bool: ...
    def extract(self, body: bytes, url: str) -> ExtractedText: ...
```

Each contract has one shared test class that every plug-in must pass. Outside packages register
through Python entry points named `claimbound.models`, `claimbound.search`, `claimbound.fetch`,
`claimbound.extract` and `claimbound.check`. Load only plug-ins named in the config file.

**Search.** SearXNG, Tavily and Exa come first. Search snippets help choose pages but are never
evidence. If a service reports that its engines were blocked, treat that as a failure, not as zero
results.

**Fixed browsing rules.** No CAPTCHA solving, disguise or paywall bypass, and no relay or archive
site used to get around a block. No setting turns these on. SearXNG contacts search engines in its
own way, so its documentation should say that this rule covers only Claimbound's own requests.

- Identify honestly as `Claimbound/VERSION
  (+https://github.com/sajalbhagatprofessional/Claimbound)`.
- Follow `robots.txt` by default, and cache it for a day. A 4xx answer allows access. A 5xx answer
  or
  a timeout means don't fetch.
- Send at most two requests at once to one site, with a second between them. Skip a site whose
  requested delay is over 10 seconds.
- On 401, 403, 429 or a challenge page, mark the page `blocked` and report it as a gap. Never retry
  with another identity. A 429 may be retried once after the time the site asks for.

**Network safety.** Any URL could point at the user's own network. Accept only `http` and `https` on
ports 80 and 443, and reject URLs that contain a username. Resolve the name, reject the request
unless **every** address is public, then connect to the address that was checked. Repeat this for
every redirect, with five at most. Stop reading after 10 MB, counted after decompression. Ignore
proxy settings in the environment unless the user turns them on, because a proxy does its own name
lookups and would skip this check.

**Extraction.** Trafilatura handles HTML and `pypdf` handles PDF. Save the text before any model
sees
it, and never change it afterward. If a page has under 200 characters of text, mark it `unsupported`
and mention the optional browser.

## 11. Hostile pages

Assume that any page may contain instructions aimed at the model.

- Put page text in a clearly marked block, and tell the model that it is data.
- Models that see page text have no tools. Code accepts only the fields in the schema.
- Keys, file paths, settings and other runs never appear in a prompt.
- A false page can still be quoted accurately. That is why results show the number of independent
  sources and mark user-generated ones.
- Keep a set of hostile test pages: hidden instructions, fake quotes, fake system messages, huge
  files, endless redirects, and links to private addresses.

## 12. What the caller sees

### MCP tools

Use the official Python SDK, version 2 (`from mcp.server import MCPServer`), over standard
input and output. The current protocol keeps no session, so every call carries the run ID. Every
call must return within 30 seconds, because some clients stop waiting after 60.

| Tool | Input | Returns |
| --- | --- | --- |
| `research_start` | see below | run ID, status, estimate, `next_check_seconds` |
| `research_status` | `run_id`, `wait_seconds` from 0 to 25 | status, round, spending, sub-questions, gaps, `next_check_seconds` |
| `research_adjust` | `run_id`, and any of `add_usd`, `add_seconds`, `add_requests`, `add_questions`, `drop_questions`, `approve`, `resume`, `cancel` | updated status |
| `research_result` | `run_id`, `part`, `cursor`, `max_chars` | one page of the result |
| `check_draft` | `run_id`, `draft` | each sentence's judgment |

`research_start` takes this. Only `question` is required:

```json
{
  "question": "How do Apache Iceberg and Delta Lake compare on upkeep?",
  "context": "Three-person data team; already uses Spark.",
  "depth": "auto",
  "max_usd": 1.0,
  "max_seconds": 900,
  "max_requests": null,
  "approve_plan": false,
  "report": false,
  "preferences": {
    "prefer_sites": [], "block_sites": [], "languages": ["en"],
    "published_after": null, "published_before": null, "region": null
  },
  "request_key": "optional text, so a repeated call doesn't start a second run"
}
```

`start` must answer quickly, so it doesn't wait for the plan. With `approve_plan`, the runner makes
the plan and then waits in `awaiting_approval`. The plan appears in `research_status`.

Errors a caller can fix have a code, one plain sentence, and what to do next. Codes are
`invalid_request`, `not_configured`, `run_not_found`, `not_ready`, `limit_too_low` and
`wrong_state`. Raise the SDK's `ToolError` for these, because it hides other exceptions' messages
from the model.

Clients that support MCP's Tasks extension (`io.modelcontextprotocol/tasks`) can use it later. The
five tools must always work without it.

### The result

```json
{
  "run_id": "run_3f9c2a7be1d04c58",
  "status": "done",
  "stop_reason": "main questions answered",
  "question": "How do Apache Iceberg and Delta Lake compare on upkeep?",
  "claims": [
    {
      "id": "C7",
      "subquestion": "What regular maintenance does each need?",
      "text": "Iceberg tables need regular compaction.",
      "verdict": "supported",
      "independent_sources": 2,
      "only_user_generated": false,
      "evidence": [
        {
          "id": "E12",
          "quote": "Tables need regular compaction to stay fast.",
          "judgment": "supports",
          "url": "https://example.org/upkeep",
          "title": "Upkeep guide",
          "published_at": null,
          "fetched_at": "2027-01-04T15:02:11Z",
          "text_sha256": "9f2c..."
        }
      ]
    }
  ],
  "conflicts": [{"claims": ["C7", "C9"], "about": "how often compaction is needed"}],
  "gaps": [{"kind": "blocked", "detail": "https://example.com refused automated access"}],
  "receipt": {
    "models": [{"role": "reader", "model": "provider/model", "requests": 31}],
    "searches": 12, "pages_read": 24, "pages_blocked": 3,
    "cost_usd": 0.18, "cost_is_exact": true, "seconds": 412,
    "same_model_read_and_checked": false, "switches": []
  },
  "next_cursor": null
}
```

`part` is `claims`, `conflicts`, `gaps`, `receipt`, `report` or `all`. Supported claims come first,
ordered by sub-question importance. Pages hold about 20,000 characters by default, and never split
one claim. A result can be read at any time, and says when the run isn't finished.

### Optional report

The writer gets claims with evidence IDs and no URLs. Code then removes any URL the model wrote,
removes markers for evidence that doesn't exist, and turns the rest into links. Finally it runs
`check_draft` on the report. Sentences that fail are marked, not hidden.

### Checking a draft

Split the draft into sentences and ignore headings and questions. For each sentence, use its cited
evidence IDs or URLs. If it has none, compare it with the five closest claims by shared words.
Return
`supported`, `contradicted`, `not_sure`, `no_evidence` or `opinion`, with the evidence IDs. A URL
that
isn't among the run's sources is always reported as `unknown_source`. This uses the run's remaining
budget, and the caller can add more.

Checking a long draft can take longer than one call allows, so it is a `draft` job in the runner,
keyed by the draft's hash. The tool waits up to 25 seconds, then returns either the answer or
`"status": "checking"`. Calling it again with the same draft collects the answer. Asking for a
report that wasn't requested at the start works the same way, through a `write` job. Both can start
the runner again for a finished run, without doing more research.

### Command line

```text
claimbound setup                     choose providers, models and limits
claimbound doctor                    test keys, models and search
claimbound ask "QUESTION" [--depth deep] [--max-usd 1] [--max-seconds 900] [--json]
claimbound runs | status ID | result ID [--report] | cancel ID | delete ID
claimbound mcp                       start the MCP server
```

## 13. Settings and keys

Settings live in `~/.config/claimbound/config.toml`:

```toml
[limits]
max_usd = 1.0
max_seconds = 900

[accounts.openrouter]
format = "openai"
base_url = "https://openrouter.ai/api/v1"
key_env = "OPENROUTER_API_KEY"
requests_per_minute = 20
requests_per_day = 50
at_once = 4

[models.free-reader]
account = "openrouter"
id = "PROVIDER/MODEL"
free = true              # or: input_usd_per_million and output_usd_per_million
context_tokens = 128000
max_output_tokens = 4000

[roles]
planner = ["free-reader"]
reader = ["free-reader"]
checker = ["free-reader"]
writer = ["free-reader"]

[search.searxng]
url = "http://127.0.0.1:8890"
```

Keys come from environment variables, or from `~/.config/claimbound/keys.env` readable only by the
user. They are never stored in the database, settings, logs, events, prompts or command arguments.
One function must remove known keys from every error and log line.

Questions and page text go to the providers the user chose. `claimbound delete` removes a run and
any
saved pages that no other run uses. Claimbound sends no usage data anywhere.

## 14. Testing

- **Normal tests** use recorded pages and a scripted model. They need no keys or internet access and
  should finish in under a minute.
- **Crash tests** kill the runner after every kind of job, restart it, and compare the final result
  with an uninterrupted run.
- **Budget tests** run many calls at once against a small limit and confirm it is never passed.
- **Hostile tests** use the pages from section 11.
- **Live tests** are marked `live`, skipped by default, and run by a person with their own keys.
- **The bench** compares Claimbound with GPT Researcher and BeHive on the same model, questions and
  limits. Only compare scores that came from the same judge.

Version 0.1 ships only if:

- it beats both tools on DRACO score and hand-checked citation accuracy, by more than repeated runs
  vary
- it has no invented links or quotes
- at least 100 verdicts have been checked by hand, and the error rate is published

Publish score, citation accuracy, cost and time together, including where Claimbound loses.

## 15. Known risks

| Risk | Response |
| --- | --- |
| Checkers are often wrong; strong ones reach [about 80% on one test](https://arxiv.org/pdf/2612.01008) | Allow "not sure", measure each supported checker, publish its error rate |
| Free models are weak or disappear | Small jobs, backup models, and the exact model recorded in every result |
| Search quality limits depth | Support several services and measure each one |
| Rules that block evasion reduce coverage | Report blocked pages as gaps |
| One person maintains the project | Small core, clear contracts, no hosted service |

## 16. Decisions and reasons

| Decision | Reason |
| --- | --- |
| Python | Best supply of extraction libraries, an official MCP kit, and the most likely contributors. Waiting on networks takes most of the time. |
| Code controls stopping | In [one study](https://arxiv.org/pdf/2610.06191), agents recognized useless searches but rarely stopped. Limits enforced by code worked. |
| About four workers | [One study](https://arxiv.org/pdf/2609.19759) found results usually peaked at four agents. |
| JSON jobs instead of tool-calling agents | Works with weak models, is easy to resume, and gives hostile pages nothing to control. |
| Checking during the run | [FlashResearch](https://arxiv.org/pdf/2510.05145v1) became faster and cited more, but its citation accuracy fell from 66% to 58%. |
| Own job table in SQLite | Nothing for users to install or run. Workflow libraries add more than we need. |
| Own provider adapters | The program handles users' keys. Two LiteLLM releases [stole credentials in March 2026](https://www.trendaisecurity.com/en-us/resources-insights/trendai-security-blog/your-ai-stack-just-handed-over-your-root-keys-inside-the-litellm-pypi-breach). |
| Evidence first, report optional | The calling agent is often a better writer than the models doing the reading. |
| Apache 2.0 | Permissive, with patent protection. |

## 17. Questions settled for version 0.1

These were open. Each now has an answer and a reason to revisit it, so building never has to wait.

| Question | Answer for 0.1 | Revisit when |
| --- | --- | --- |
| Which checker? | A normal model call. A small local checker is a later plug-in. | We have 100 hand-checked verdicts, and a local checker comes within 3 points of the model's accuracy |
| Different models for different roles? | Any mix is allowed. The setup command uses one good model for all four roles. | The bench shows a cheaper reader keeps citation accuracy within normal variation |
| Check claims singly or together? | Up to five together, to save requests | Single checks are at least 3 points more accurate on the hand-checked set |
| Reuse pages between runs? | No. Fetch again each time. | Release 0.2 |
| Support MCP Tasks? | No. The five tools work everywhere. | Two popular clients need it |
| Run several machines? | No. One machine and one SQLite file. | Not planned |
| Follow links inside pages? | No. Use search results only. | The bench shows that missed primary sources are a common gap |
| Use a full browser? | Optional add-on, never the default | More than 15% of pages in bench runs have no readable text |
| Native Windows? | The engine should work there. The bench needs WSL. | Users report problems |
