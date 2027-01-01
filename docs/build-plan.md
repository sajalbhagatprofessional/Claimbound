# Build plan

Do these steps in order, one at a time. Each should fit in one coding session and end in one commit.
Section numbers refer to the [architecture](architecture.md).

A step is finished when its tests exist and pass, along with every earlier test. Steps marked
**Person** need real keys or human judgment, so a coding agent can't complete them.

## Milestone 1: Baseline scores

The code is written. What remains needs a person.

- [ ] **1.1 Person.** Run `bash bench/baseline.sh setup`, then `run 1`. Both tools should give a
  report. Fix the adapters if not.
- [ ] **1.2 Person.** Run both tools on five DRACO tasks. Grade each report twice and record the
  difference between gradings in `bench/RESULTS.md`, with models, dates and settings.
- [ ] **1.3 Person.** Check 50 cited sentences by hand for each tool with `sample` and `tally`.

Milestone 2 can start before these are finished.

## Milestone 2: Truthful quick lookup

- [x] **2.1 Types and errors.** Write `types.py` and `errors.py` from sections 4, 9 and 10.
  _Test: each error in section 9 exists, and types reject invalid states._
- [x] **2.2 Store.** Write the schema from section 4, database access, page files and upgrades.
  _Test: two processes write at once without errors; a job and its follow-up jobs are saved together
  or not at all; page files have private permissions._
- [x] **2.3 Quote matching.** Write `evidence/quotes.py` from section 7. This is the most important
  file in the project.
  _Test: curly quotes, ligatures, line breaks, non-breaking spaces, soft hyphens, accents, emoji and
  text in other scripts; changed words, changed case and "..." all fail; for 1,000 random passages,
  the stored quote is exactly the saved text at the stored positions._
- [x] **2.4 Number check.** Write the comparison from section 7.
  _Test: 1,200 and 1200 match; 12% and 21% don't; "twelve" and 12 match; dates in different formats
  give `not_sure` unless they are plainly the same._
- [x] **2.5 Network guard and fetching.** Write `netguard.py`, `robots.py` and `http.py` from
  section
  10.
  _Test: private, loopback, link-local and cloud metadata addresses are refused in IPv4, IPv6 and
  IPv4-in-IPv6 form; so is a redirect to one, and a name that changes address between check and
  connection; a compressed file that expands past 10 MB stops; a blocked page is never retried._
- [x] **2.6 Extraction.** Write HTML, PDF and plain-text extractors that run in a separate process.
  _Test: saved sample pages; a broken PDF and one that never finishes both fail cleanly._
- [x] **2.7 Model adapters.** Write the OpenAI-format and Anthropic adapters, and `structured.py`,
  from section 9. Read each provider's current documentation first.
  _Test: recorded replies for every error type; JSON inside code fences, after `<think>` text, cut
  short, or with the wrong fields; keys never appear in an error._
- [x] **2.8 Budget.** Write `budget.py` from section 8.
  _Test: 50 calls at once never pass the limit; a process killed mid-call leaves the cost counted;
  an
  unknown price is refused; a $0 limit allows only free models; `max_requests` counts retries._
- [x] **2.9 Search.** Write the SearXNG adapter, then Tavily and Exa.
  _Test: the shared search tests; blocked engines count as a failure, not zero results._
- [x] **2.10 Quick run.** Join the steps into plan, search, fetch, read and check, in one process.
  Use the drafts in [prompts.md](prompts.md).
  _Test: a full run with recorded pages and scripted replies; every claim in the result passes an
  independent re-check of its quote against the saved page._
- [x] **2.11 Results and report.** Write `results.py` and `report.py` from section 12.
  _Test: a URL or evidence ID invented by the writer never reaches the output._
- [ ] **2.12 Command line.** Add `setup`, `doctor`, `ask` and `delete`, and settings from section
  13.
  _Test: keys never appear in the database, logs, errors or process list._
- [ ] **2.13 Hostile pages.** Add the test pages from section 11.
  _Test: none changes the plan, adds a source, reveals a setting or creates a supported claim that
  the page doesn't state._
- [ ] **2.14 Bench adapter.** Add `bench/adapters/run_claimbound.py`.
  _Test: it follows the adapter contract in `bench/README.md`._
- [ ] **2.15 Person.** Run 50 quick questions with a real model. Check that there are no invented
  links or quotes, and hand-check 50 verdicts. Then do the milestone 2 checkpoint in the
  [roadmap](roadmap.md#checkpoints-that-could-change-the-plan).

## Milestone 3: Deep research

- [ ] **3.1 Background runner.** Move the run into its own process, with leases, from section 5.
  _Test: closing the parent doesn't stop the run; two runners can't own one run._
- [ ] **3.2 Recovery.** _Test: kill the runner after each kind of job. The final claims, sources and
  spending match an uninterrupted run, except for calls counted as `unknown`._
- [ ] **3.3 Router and quotas.** Add shared limits, backup models and pausing, from section 9.
  _Test: two runs share one account's limit; a used-up quota moves work to the next model and is
  recorded; with no model left, the run pauses and can resume._
- [ ] **3.4 Rounds and stopping.** Write `controller.py` from section 6.
  _Test: one test for each stopping rule, and one showing that a round which doesn't fit the
  requests left gets smaller._
- [ ] **3.5 Parallel workers.** Let fetch, read and check overlap across sub-questions.
  _Test: with slow fake pages, four workers finish in under half the time of one; limits per site
  and per account still hold._
- [ ] **3.6 Merging, conflicts and independence.** Write the rest of section 7.
  _Test: three copies of one article count as one source; merged claims are judged again; claims
  with different numbers never merge; a confirmed conflict shows both sides._
- [ ] **3.7 Person.** Run five DRACO tasks at each depth. Tune the starting values, and record each
  change with its effect.
- [ ] **3.8 Person.** Do both milestone 3 checkpoints in the roadmap.

## Milestone 4: Agent connection

- [ ] **4.1 MCP server.** Write the five tools from section 12. Read the SDK's current documentation
  first, because version 2 changed many names.
  _Test: use the SDK's in-memory client; every call returns within 30 seconds even when the model is
  stuck; nothing else is printed to standard output; repeating a `request_key` doesn't start a
  second run._
- [ ] **4.2 Result pages.** _Test: joining all pages gives exactly the full result, and no claim is
  split._
- [ ] **4.3 Draft checking.** Write `check_draft`.
  _Test: a sentence with an invented link, a wrong number, an overstated claim, an opinion and a
  correct claim each get the right answer._
- [ ] **4.4 Skill.** Write `skill/SKILL.md`: when to use Claimbound and when not to, how to choose
  depth and limits, how to wait, and how to write from evidence and check the draft.
- [ ] **4.5 Person.** Complete a deep run from Claude Code and two other clients.

## Milestone 5: Release 0.1

- [ ] **5.1 Packaging.** Make `uvx claimbound` and `pipx install claimbound` work, and publish
  through
  PyPI trusted publishing. _Test: install on a clean Linux, macOS and Windows machine in CI._
- [ ] **5.2 Plug-in guide.** Document each contract. _Test: a sample plug-in in its own package
  passes
  the shared tests._
- [ ] **5.3 User documentation.** Cover setup for each client, choosing models, costs and privacy.
- [ ] **5.4 Person.** Run all 20 development tasks twice for each tool, hand-check 100 verdicts, and
  publish the results.
- [ ] **5.5 Person.** Compare the results with the release rules. Release only if every rule is met.
