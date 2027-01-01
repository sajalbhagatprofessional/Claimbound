# Roadmap

## The bet

AI agents can already search the web. Claimbound is worth building only if an agent that uses it
gives **better-supported answers than the same agent working alone**, within a limit the user sets.
Everything below exists to prove or disprove that early.

## Releases

Each release starts only when the one before it has passed its test.

| Release | What people get | It passes when |
| --- | --- | --- |
| **0.0: Test bench** (built) | A fair way to compare research tools | The same reports scored twice give a known difference, and both baseline tools have scores |
| **Milestone 2: Quick lookup** | `claimbound ask` answers a simple question with real quotes | No invented links or quotes on 50 questions and every hostile page |
| **Milestone 3: Deep research** | Parallel work, gaps, limits and recovery | A run killed at any point finishes correctly, and no run passes its limits |
| **Milestone 4: Agent connection** | The five MCP tools and the skill | Claude Code and two other clients each complete a deep run |
| **0.1: First public release** | One-command install and published results | It meets the [release rules](architecture.md#14-testing) |
| **0.2: Cheaper and faster** | Saved pages reused with their dates shown, a small local checker, more search services | A repeat question costs at least 40% less, with no loss in citation accuracy |
| **0.3: Harder sources** | Academic search, company filings, tables, optional browser | Better scores on the DRACO tasks that failed for lack of sources |
| **1.0: Stable** | Tool and plug-in contracts that won't break | Three months without a breaking change, and at least two plug-ins maintained by other people |

After 1.0, consider logged-in pages and charts. Each needs its own safety design first.

## Checkpoints that could change the plan

Test the bet before investing in the next stage. The targets are judgment calls, set now so that
results can't tempt us to move them.

| After | Check | If it fails |
| --- | --- | --- |
| Milestone 2 | On 20 quick questions, compare an agent with its own search against the same agent using Claimbound. Check every cited sentence by hand. | If citation accuracy isn't at least 10 points higher, fix reading and checking before building depth |
| Milestone 3 | Compare deep runs with GPT Researcher and BeHive on 20 DRACO tasks | If depth is the weak part, improve search first. Don't add workers. |
| Milestone 3 | Compare one worker with four at the same budget | If four aren't clearly better, make one the default and keep the simpler design |
| Milestone 4 | Use it for real questions for two weeks | If it isn't the tool you reach for, find out why before releasing it |

If Claimbound still doesn't beat an agent working alone after two rounds of fixes, turn the quote
matcher and `check_draft` into a small standalone checking tool. That part is useful by itself, and
it already works without the research engine.

## Where it can and can't win

| Against | We can win on | We probably can't win on |
| --- | --- | --- |
| Gemini and ChatGPT research | Evidence you can re-check, your choice of models, spending limits, running locally | Size of search index, raw model strength |
| Commercial research APIs | Openness, no fixed vendor, draft checking | Price and speed. [Parallel lists runs at $0.10 to $0.30](https://parallel.ai/articles/best-deep-research-apis-for-enterprise-ai-applications-in-2026). |
| GPT Researcher and BeHive | Limits that hold, recovery, checks before the answer is returned | Number of features, existing users |

## What could go wrong

Written as if the project had already failed, to find the causes now.

1. **We built an engine and never proved it helped.** The checkpoints above come before more
   features.
2. **Quotes were real but claims were still wrong.** Hand-check verdicts in every milestone, and
   publish the error rate.
3. **Free models made testing too slow.** Quick runs fit free limits. Plan deep runs for a plan with
   about 1,000 requests a day, or a small paid budget. Use recorded replies for everything else.
4. **Refusing to evade blocks left too many gaps.** Measure the share of blocked pages. Add services
   that license content before considering anything else. The browsing rules don't change.
5. **The project grew too large for one person.** Say no to features outside this roadmap. New
   search services and models belong in plug-ins.
6. **The coding agent wrote plausible code that broke a promise.** Each promise has its own test in
   the [build plan](build-plan.md), and those tests can't be weakened to make a change pass.

## Attracting contributors

- From milestone 2, label small jobs "good first issue": a search service, an extractor, a hostile
  page or a test question.
- Publish results for every release, including losses. Few research tools do, and it gives people a
  reason to trust the project and to improve it.
- At 0.1, post a short write-up of one finding from the bench. Lead with the finding, not the tool.
