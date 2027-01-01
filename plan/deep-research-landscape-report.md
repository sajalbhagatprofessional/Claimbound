# Open-source deep research harness — build on existing, or build his own?

*Research date: Dec 31, 2026. Sources verified from primary repos/docs/papers; vendor benchmark numbers are vendor-reported unless noted.*

## Verdict up front

**Build his own — by extending the deterministic pipeline he already has, mining ideas from the best OSS harnesses, and benchmarking against GPT-Researcher as the public baseline. Do not adopt or fork any existing harness wholesale.**

Why, in one paragraph: every serious OSS candidate cites **post-hoc** (model writes prose, attaches citations, optionally a checker audits after). The best measured citation precision in the OSS set is ~56% (GPT-Researcher on DeepResearch Bench, their own docs). Closed products are better but still weak: DeepResearch Bench FACT measured citation accuracy Gemini Deep Research 81.44%, OpenAI 77.96%, Perplexity 90.24%, Grok 83.59% — roughly 1 in 5 cited claims in deep reports is not supported by its linked page. Sajal's existing design — **citations bound at extraction to evidence chunk IDs + NLI judge before synthesis, 0 fabricated URLs hard gate** — attacks the cause and is structurally absent from every candidate evaluated. Adopting any of them would *downgrade* his differentiator. The two most-adoptable originals are also dead: LangChain Open Deep Research is archived/read-only, Jina node-DeepResearch is explicitly unmaintained. What OSS *does* offer is a rich set of stealable mechanisms (below), and the 2026 newcomers (LongCat-DeepResearch, hyperresearch, Feynman) validate that the energy has moved toward exactly his shape: spec-driven, verifier-gated, provenance-carrying pipelines.

The product he described — a specialist research harness with its own LLM routing, exposed as a tool to any existing agent so token-heavy research is outsourced — **does not exist in that exact form**. Existing tools are either end-user apps (Vane, GPT-Researcher UI), coding-agent skills requiring paid seats (hyperresearch), trained models needing GPUs (Tongyi, MiroThinker), or general agent harnesses (DeerFlow). An **MCP-server-first, citation-integrity-guaranteed research tool** that any agent (Claude Code, OpenCode, Spark, Codex) can call is a genuine gap — and it is precisely the shape that attracts contributors, because every agent builder needs it and none wants to build provenance themselves.

---

## 1. Landscape

### Summary table

| Candidate | Class | Architecture | Citation integrity | Free-tier fit | Health | Verdict |
|---|---|---|---|---|---|---|
| GPT-Researcher | Harness | Planner→parallel crawlers→publisher; recursive deep mode | Post-hoc; new `verify_citations()` + fact-checker; ~56% precision (own bench) | Strong: Gemini/Groq/OpenRouter/SearXNG documented | v3.9.1 Dec 27 2026, ~31.4k★, Apache-2.0 | **Steal + benchmark baseline** |
| LangChain Open Deep Research | Harness | Scope→supervisor→parallel sub-agents→compression→write | Two post-hoc LLM citation passes, no verifier | Needs tool-calling+structured output; ~$0.46/task default | **Archived Aug 2026**, MIT, 12.7k★ | Steal ideas; ignore as dependency |
| HF Open Deep Research | Example | Manager CodeAgent + text-browser ToolCallingAgent | None (GAIA exact-answer) | Library yes; example defaults o1+SerpApi | Library active 31k★; example is 2025 artifact | Steal text-browser ideas |
| dzhng/deep-research | Harness (<500 LoC) | Recursive breadth×depth SERP loop | LLM "learnings", sources listed post-hoc | OpenRouter/Gemini yes; Firecrawl-only search | Dormant, MIT, 20k★ | Steal loop shape; ignore code |
| Jina node-DeepResearch | Harness | Single-agent gaps-queue loop, token budget | Footnotes model-generated; "has refs?" gate | Gemini + free Jina tokens (historical) | **Unmaintained** Dec 2026, Apache-2.0 | Ignore; steal gaps-queue + budget stop |
| STORM / Co-STORM | Harness (research prototype) | Perspective discovery → simulated expert conversations → outline → section writing | ~85% citation precision/recall (original eval) | LiteLLM incl. SearXNG; call volume heavy | MIT, ~31.9k★, no push since Sep 2025 | **Steal perspective discovery** |
| DeerFlow 2.0 (ByteDance) | General agent harness | LangGraph super-agent: sub-agents, memory, skills, sandbox | Prompt/skill-level only | Model-agnostic but heavy, wants strong tool models | MIT, 88k★, very active | Steal infra ideas; ignore as research core |
| Vane (ex-Perplexica) | Answer engine | SearXNG + LLM cited answers, Speed/Balanced/Quality | Numbered citations, no binding/NLI | Excellent: Gemini/Groq/Ollama | MIT, 38.7k★, slower releases | Adopt only as quick-answer UI |
| WebThinker | Trained-model framework | Reasoning model searches/drafts mid-thought | No extraction binding | Poor: served 32B models | MIT, NeurIPS 2025, 1.5k★ | Steal gap-triggered search idea |
| Tongyi DeepResearch | Trained model (30B-A3B) | RL-trained browsing, ReAct/IterResearch | Model trajectory, no provenance contract | Poor locally; OpenRouter route not inherently free | Apache-2.0, 20k★, quiet since Feb 2026 | Ignore as harness |
| MiroThinker | Trained model family | Interactive scaling, up to 300 tool calls | Step-level reliability, no citation gate | Poor: 30B–235B, SGLang/vLLM | Apache-2.0, 8.5k★, active | Ignore; steal step-verification framing |
| Search-o1 | Inference framework | Search during reasoning + Reason-in-Documents compression | Compression risks provenance | Local LRM assumed; Bing API dead | MIT, EMNLP 2025, 1.3k★ | Steal Reason-in-Documents + evidence IDs |
| LongCat-DeepResearch (2026) | Multi-agent harness | Executable `ResearchSpec`; isolated section researchers; global→local editing | Evidence-aware but warns citations may be wrong | **Excellent**: stdlib-only, 3 backend methods to implement | MIT, Sep 2026, 35★, immature | **Fork/mine — strongest candidate** |
| hyperresearch (2026) | Coding-agent skill | 16-step tier-adaptive pipeline, contradiction graph, source vault | Cite-checker + verbatim-quote lint + retraction block (post-hoc) | Poor: requires Claude Code/Codex seats | MIT, Apr 2026, ~5.3k★ | **Steal citation gates** |
| Feynman (2026) | CLI research agent | Researcher/verifier/reviewer/writer, parallel researchers | Verifier agent + provenance sidecar file | Academic APIs mostly free; telemetry default-on | MIT, Mar 2026, 11k★, 195 releases | Steal verifier/provenance workflow |
| Local Deep Research (2026-risen) | Harness | SearXNG + local/hosted LLM, encrypted source library | Post-hoc | Strong: Ollama/OpenRouter/Gemini | MIT, v2.1.1 Dec 24 2026, very active | Steal egress-scope/library ideas |
| EvoScientist (2026) | Research-agent harness | Specialist agents, memory, skills, MCP | Not extraction-bound | Provider-flexible | Apache-2.0, Jan 2026, active | Watch |

Key sources: [GPT-Researcher](https://github.com/assafelovic/gpt-researcher) · [LangChain ODR](https://github.com/langchain-ai/open_deep_research) · [smolagents](https://github.com/huggingface/smolagents) · [dzhng](https://github.com/dzhng/deep-research) · [Jina](https://github.com/jina-ai/node-DeepResearch) · [STORM](https://raw.githubusercontent.com/stanford-oval/storm/main/README.md) · [DeerFlow](https://github.com/bytedance/deer-flow) · [Vane](https://github.com/ItzCrazyKns/Vane) · [WebThinker](https://github.com/RUC-NLPIR/WebThinker) · [Tongyi](https://github.com/Alibaba-NLP/DeepResearch) · [MiroThinker](https://github.com/MiroMindAI/MiroThinker) · [Search-o1](https://github.com/RUC-NLPIR/Search-o1) · [LongCat](https://github.com/meituan-longcat/LongCat-DeepResearch) · [hyperresearch](https://raw.githubusercontent.com/jordan-gibbs/hyperresearch/main/README.md) · [Feynman](https://github.com/Companion-Inc/feynman) · [Local Deep Research](https://github.com/LearningCircuit/local-deep-research/tree/851be5b56a1f64f21075c63b323cb64856de3a56) · [EvoScientist](https://github.com/EvoScientist/EvoScientist)

### Per-candidate notes (the ones that matter)

**GPT-Researcher** is the only original that is alive, report-shaped, and provider-flexible (Tavily/Bing/DDG/SearXNG/Exa/arXiv/PubMed/MCP retrievers; Gemini/Groq/OpenRouter/Ollama/LiteLLM; explicit free-tier configs). Its Dec 2026 releases are visibly patching post-hoc citation failure modes: v3.9.1 fixed findings credited to the wrong source; v3.9.0 added `verify_citations()`, references limited to retrieved sources, a fact-checker, and a `max_cost` budget cap. Cost measured ~$0.08/~1 min standard, ~$1.30/7–12 min deep on paid defaults. Steal: retriever-plugin interface, context filtering, cost caps. Use as the **public baseline to beat on citation precision**, run free on Gemini/Groq + SearXNG. Caveat: docs admit optimization for GPT models; web UI had script/PDF injection fixes in v3.9.0 — don't expose unpatched.

**LangChain Open Deep Research** — best-documented supervisor pattern (research brief as north star, parallel sub-agents with isolated contexts, compression), and archived. Its compression stage is also a provenance hazard: findings rewritten by an LLM twice before citation. Steal the brief + parallelization heuristics; forking an archived repo with stale LangGraph pins is a maintenance trap. Successor energy is in Deep Agents.

**STORM** — the perspective-discovery pre-writing stage is still the best coverage mechanism in OSS: discover stakeholder/technical/economic/adversarial perspectives from similar-topic articles, simulate expert conversations, then outline. Co-STORM's mind map = inspectable coverage map. Citation precision ~85% in original eval; authors say not publication-ready. Steal perspective discovery into Scope; ignore the writing layer.

**DeerFlow 2.0** — no longer a deep-research framework; a general LangGraph super-agent (88k★). Citation quality is skill/prompt-level. ByteDance warns gateway admin = host code execution, tool approval off by default. Steal: sub-agent context isolation, filesystem offloading, skills as bounded procedures, provider abstraction. Adopting it trades narrow provenance guarantees for a huge attack/maintenance surface on his VPS.

**Trained models (Tongyi, MiroThinker, WebThinker)** — impressive BrowseComp/GAIA/HLE numbers (MiroThinker-1.7: 74.0% BrowseComp vendor-reported), but those benchmarks measure *finding answers*, not *citations supporting claims*. All need 30B+ serving or paid endpoints; none offers a provenance contract. At most, a future researcher-model behind his evidence/verify layers. Never the citation authority.

**LongCat-DeepResearch** — closest 2026 newcomer to his shape: executable `ResearchSpec` (sections, claims to investigate, source types, exclusions, acceptance criteria), planners+judge+critic+reviser, section-isolated researchers, global editor → section-scoped revisions (no whole-report rewrite breaking bindings). Stdlib-only; operator implements `llm`/`web_search`/`web_fetch` — his SearXNG + Playwright fetch plug straight in. Honest warning in-repo: reports may contain unsupported claims/incorrect citations. Benchmarks (55.25 DeepResearchBench) used its enhanced native model/tools — free-tier transfer unproven. 35★, immature. **Mine the ResearchSpec + editing model; optionally fork-benchmark it head-to-head on identical models/budgets.**

**hyperresearch** — strongest citation *gates* in OSS: cite-checker audits every citation, verbatim-quote linting, retraction hard-block, syndication clustering so reprints don't count as independent consensus, persistent source vault, scholarly clients (OpenAlex/Crossref/EDGAR/FRED/ClinicalTrials). But runtime is Claude Code/Codex (paid seats) and its DRACO #1 claim is 10 vendor-chosen tasks. Steal the gates into Verify; ignore the runtime.

**Feynman** — verifier agent + provenance sidecar (sources used, what was verified) is the closest existing thing to his audit.json story; academic source list (alphaXiv/Semantic Scholar/OpenAlex/PubMed/Europe PMC) mostly free APIs. Telemetry default-on. Steal workflow + source list.

**Vane** — excellent self-hosted quick-answer UI (SearXNG + Gemini/Groq/Ollama). Different product from verified deep reports; its output must never inherit his provenance claims without passing Fetch→Evidence→Verify.

### Benchmark caution

DeepResearch Bench II (9,430 expert binary rubrics) found even leading agents satisfy <50% of rubrics; BrowseComp/GAIA/HLE measure answer-finding, not claim support. Citation audits consistently show high URL validity/relevance but weak claim-level support (38.9–76.8% fact-check range in a 2026 secondary synthesis). **Real link, relevant page, unsupported sentence** is the central failure mode — exactly what extraction-bound citations + NLI prevent. Any harness claim without a FACT-style citation-accuracy number should be treated as marketing.

---

## 2. What closed deep research does well (transferable best practices)

- **Anthropic (orchestrator-worker):** lead plans, parallel subagents search in isolated contexts, return condensed findings. "The essence of search is compression." Opus lead + Sonnet subagents beat single-agent Opus by 90.2% on internal eval, mainly breadth-first. Effort tiers are explicit: simple = 1 agent/3–10 tool calls; comparison = 2–4 subagents/10–15 calls; complex = 10+ subagents. Token economics: agents ~4× chat, multi-agent ~15×; token usage alone explained 80% of BrowseComp variance. Biggest early failure: vague subagent briefs → duplicated/gapped work. Fix: briefs carry objective, output format, source guidance, boundaries. [Anthropic engineering](https://www.anthropic.com/engineering/multi-agent-research-system)
- **OpenAI Deep Research:** RL-trained browsing model (o3-based), 5–30 min runs, hundreds of sources, sandboxed Python. The policy is in weights, not prompts — OSS imitates it, doesn't have it. [System card](https://deploymentsafety.openai.com/deep-research)
- **Gemini Deep Research:** editable plan before compute spend (cheapest steering point), async task manager, 1M context + session RAG, Canvas artifacts (editable doc, quizzes, audio, charts). Loop: Plan → multi-source search → iterate → output, with self-critique synthesis passes. [Gemini](http://gemini.google/overview/deep-research/)
- **Perplexity:** speed-optimized loop, 2–4 min; highest FACT citation accuracy (90.24%) at lower citation volume — volume vs accuracy is structural. Its harness on Opus 4.6 beat bare Opus+search by ~11 DRACO points (70.5 vs 59.8): **orchestration itself carries a large share of quality — that is the OSS opportunity.** [DRACO](https://www.perplexity.ai/hub/blog/evaluating-deep-research-performance-in-the-wild-with-the-draco-benchmark)
- **Evals:** DeepResearch Bench RACE (reference-anchored report quality) + FACT (statement–URL re-fetch support check); DRACO binary per-criterion rubrics with negative criteria penalizing hallucination; Anthropic: start ~20 golden queries, judge outcomes not paths, single LLM judge 0–1 + pass/fail, human spot-checks catch what evals miss (SEO-farm source bias). Report tokens/latency/cost beside quality; contamination hygiene (canaries, unpublished golden answers). [DeepResearch Bench](https://ar5iv.labs.arxiv.org/html/2506.11763)

Design checklist distilled: editable plan → effort tiers with hard caps → structured briefs → two-level parallel fan-out with per-worker timeouts → wide→narrow queries → explicit gap list + deterministic stop rules → source tiering/dedup/conflict-surfacing before synthesis → citations bound at extraction, NLI-verified pre-synthesis → subagent outputs to filesystem, references to coordinator → checkpoint/resume → model routing by role (cheap extraction, strong planning/synthesis/judging) → report as artifact with "could not verify" section → eval from day one.

---

## 3. Build-vs-adopt recommendation

**Extend his pipeline; do not fork GPT-Researcher or DeerFlow; optionally fork-benchmark LongCat.**

- Forking GPT-Researcher inherits post-hoc citation architecture — retrofitting extraction-binding into it means rewriting its core (planner/crawler/publisher all pass summaries, not evidence records). He'd maintain a large codebase whose central guarantee he must replace. Better: keep it as the **named baseline** his README benchmarks against ("citation precision X% vs GPT-Researcher ~56% on same models/budget") — that comparison is the marketing.
- Forking DeerFlow inherits a general code-executing agent surface, security warnings, and heavy ops — opposite of narrow provenance tool.
- LongCat is small, stdlib-only, MIT, and its ResearchSpec/editing model complements his pipeline. Mining ideas is enough; a time-boxed fork-benchmark (same questions/models/search/budget) would produce a publishable comparison and possibly upstream contributions (his 100+ PR plan) — but his repo should not depend on a 35★ immature codebase.
- His existing assets already cover the hard parts nobody else has: evidence chunk IDs bound to URL+hash+timestamp, mechanical citation check, NLI judge, audit.json, SearXNG+Tavily/Exa search, Playwright/Chromium truth-tier rendering + Lightpanda bulk (approved Dec 31), inbox/outbox job mode, golden-question benchmark harness, free-tier model routing (Gemini flash-lite bulk → OpenRouter → Groq judge). The gap to "deep research harness" is orchestration depth (planning, parallelism, gap loops, artifact output, MCP interface), not a new core.

---

## 4. If build-own: concrete design

Working name placeholder: **Provenance-first deep research harness** (naming in §5).

### Core principle (the differentiator, stated as a contract)
> No claim enters a report unless it is bound to an extracted evidence span (URL, fetch timestamp, content hash, chunk ID) and passes an entailment check. Unsupported claims are removed or explicitly labelled inference. Fabricated URLs are mechanically impossible, not merely checked for.

### Components (evolving current pipeline)
1. **Spec/Plan** — question → editable `ResearchSpec` (LongCat steal): sub-questions, perspectives (STORM steal: stakeholder/technical/economic/adversarial/failure-mode), required source types, freshness, exclusions, acceptance criteria, effort tier + hard budgets (tokens/tool-calls/wall-clock). Returned to caller for approval in interactive mode; auto-approved in agent mode.
2. **Search** — multi-provider (SearXNG backbone; Tavily/Exa when keys present; academic lane: OpenAlex/Semantic Scholar/arXiv/PubMed/EDGAR/FRED — Feynman/hyperresearch steal), wide→narrow queries, canonical-URL + content dedup, syndication clustering (reprints ≠ independent consensus), source tiering (primary/official > reputable secondary > aggregator > social/SEO), relevance gate.
3. **Fetch/Extract** — httpx+trafilatura fast path; Lightpanda bulk rendering; Playwright/Chromium truth tier for JS-heavy and all load-bearing verification; pypdf; robots/rate-limit respect, no evasion; raw archive + sha256 + timestamp. Persistent **source vault** (hyperresearch/Local Deep Research steal) with freshness checks — reuse verified sources before spending quota.
4. **Evidence** — chunks with stable IDs; structured evidence packets (claim, verbatim span, URL, timestamp, ID) — Search-o1's Reason-in-Documents with provenance kept.
5. **Research workers** — parallel section/sub-question workers with isolated contexts and structured briefs (Anthropic steal), each writing only from its evidence set; gap-triggered search (WebThinker steal, deterministic): missing evidence emits a targeted search task, never writer improvisation. Explicit gap list; loop ends on gaps-closed or budget-spent.
6. **Verify** — mechanical citation resolution (missing ID = fabricated, removed); NLI judge per claim (Groq gpt-oss-120b, fallback 20b); verbatim-quote lint; retraction check; contradiction graph across sources (hyperresearch steal) — conflicts surfaced, never averaged; confidence from evidence count/agreement/kept-claim ratio.
7. **Synthesize/Artifact** — section-scoped drafting, global editor pass for duplication/contradiction/ownership, local patches only (LongCat steal — never whole-report regen breaking bindings); self-critique pass conditioned on evidence set; output `report.md` (exec summary, findings with [n] citations, tables, conflicts, "could not verify" section) + `sources.json` + `evidence.json` + `audit.json` (claims, verdicts, FACT-style citation accuracy + effective citations, tokens/latency/cost). Optional HTML artifact rendering later.
8. **Model routing** — role-based: Gemini flash-lite scope/extract/draft bulk → OpenRouter free fallback → Groq judge; provider-agnostic OpenAI-compatible interface so any agent's keys work; per-run cost/token ledger with hard caps (GPTR steal).

### Interfaces (this is the "give it to an existing agent" part)
- **MCP server** (primary): `research(question, depth, budget) → report + audit`, `research_plan(...)` for editable-plan mode, `research_status(job_id)` async. Any MCP client (Claude Code, OpenCode, Codex, Cursor, Spark) outsources token-heavy research in one tool call.
- **CLI**: `research run "..." --depth deep --out dir` (exists today).
- **Inbox/outbox job files** (exists): resumable long runs on free boxes that idle-pause; checkpoint/resume per stage (Anthropic/Gemini steal).
- **Python library** import for pipelines (Argus, Worker).

### MVP vs v2
- **MVP (his own use + public repo):** current pipeline + ResearchSpec/perspectives in Scope + parallel section workers + gap loop + contradiction/retraction/quote gates in Verify + MCP server wrapper + eval suite (below) + README with baseline comparison. Runs InstaBox primary, VPS secondary; free tiers only.
- **V2:** HTML artifact output, academic/regulatory source lanes, source-vault reuse across runs, async job API with webhooks, Stagehand AI-primitive extraction for repeatable portals, multi-model judge panel option, DeepResearch Bench/DRACO-style public leaderboard submissions.

### Eval/benchmark suite (contributor magnet + quality gate)
- ~20 golden questions → grow; RACE-style reference-anchored rubrics + DRACO-style binary criteria with negative criteria; FACT-style citation accuracy + effective citations as headline metric; BrowseComp-style short-answer persistence subset; tokens/latency/cost beside every score; contamination hygiene.
- Public baseline runs: his harness vs GPT-Researcher vs (where free) Vane, same models/search/budget. Publish raw audits.

### Why contributors would come (differentiation, not another clone)
1. **The contract**: only harness where fabricated citations are mechanically impossible and every claim is entailment-checked pre-synthesis — measurable, publishable number vs 56% OSS / 78–90% closed.
2. **Agent-tool-first**: MCP server any agent can call; competitors are apps/skills/models. Every agent builder is a potential user/contributor.
3. **Free-tier-native**: designed for Gemini/Groq/OpenRouter + SearXNG self-hosting; competitors assume paid search/models or GPUs.
4. **Provenance artifacts**: audit.json/evidence vault make research reproducible and inspectable — researchers/journalists/analysts care.
5. **Eval transparency**: public golden set + baseline comparisons invite "beat this number" contributions (new retrievers, extractors, judges as plugins).

---

## 5. OSS strategy note

- **Positioning**: "the deep research tool your agent calls when citations must be true." Not "another deep research agent." Name should signal provenance/verification, be short, searchable, available on GitHub/PyPI — candidates to check (not verified): Verity, Citebound, Groundwork, Provenance, Attest. Verify trademark/namespace before committing; avoid names colliding with existing research tools.
- **README/demo/evals as magnets**: 60-second MCP quickstart (`claude mcp add ...`), one demo report with clickable claim→span provenance, headline eval table vs GPT-Researcher/closed FACT numbers, architecture diagram, plugin interfaces (retriever/extractor/judge) with good-first-issues. Evals in-repo, runnable free.
- **License**: Apache-2.0 (patent grant, enterprise-friendly; GPTR/Tongyi precedent) or MIT (max adoption; LongCat/hyperresearch precedent). Recommendation: **Apache-2.0** — signals seriousness, still permissive. Avoid AGPL (Lightpanda/Skyvern lesson: deters embedding, which is his distribution model).
- **Maintenance reality for a student**: narrow scope is the survival strategy — harness + MCP + evals, not a UI/app platform. Plugin interfaces let contributors own retrievers/extractors. Pin deps, deterministic core = fewer breakage modes than agent-loop competitors. Budget: a few hours/week triage once public; archive-or-maintain decision each semester. His own daily use (Argus, Worker, Spark outsourcing) is the dogfood that keeps it alive — projects die when the author stops needing them.
- **Portfolio/moat**: directly stacks DE + LLM app engineering (RAG, agents, evals). A flagship repo with published evals + MCP integration + baseline comparisons is stronger evidence than scattered PRs, and complements the 100+ PR plan (upstream fixes to LongCat/GPTR count too). Interview story: "closed deep research cites at 78–90% accuracy; mine is bound-at-extraction and measured at X%, on free tiers."

---

## 6. Honest gaps

**What closed products have that free-tier OSS cannot match:**
1. Frontier model quality as token-efficiency multiplier (Sonnet 3.7→4 beat doubling tokens; free models need more tokens, free tiers cap exactly that).
2. Compute budget: closed runs burn ~300k–780k input tokens, 2–30 min; 10+ parallel subagents on free rate limits is quota management, not just design.
3. RL-trained browsing policy in weights (OpenAI/Gemini) vs prompted imitation — worse stop/continue, reformulation, conflict handling.
4. Proprietary search index/corpora (Google grounding, X firehose, Perplexity index) + private connectors (Gmail/Drive). SearXNG/Tavily/Exa free recall ceiling is lower before reasoning starts.
5. 1M context + session RAG + async infra maturity.

**Where his design can actually beat them:**
1. **Citation integrity by construction** vs 78–90% FACT accuracy closed, ~56% OSS best-measured.
2. **Provenance/reproducibility**: evidence vault, hashes, audit trail, deterministic stages — closed products are black boxes.
3. **Cost**: $0 marginal on free tiers vs per-query compute; self-hosted, private, no data leaving his boxes.
4. **Source policy control**: tiering, exclusions, domain specialization (Argus gov sources, academic lane) — closed products optimize for average user.
5. **Harness quality itself**: ~11 DRACO points from orchestration on same model proves headroom exists independent of model budget.

**Risks to name plainly:** judge quality bounded by gpt-oss-120b (NLI errors both ways); free-tier quota caps depth (deep runs must be resumable jobs); SearXNG engine rate-limiting; synthesis prose quality below Gemini/Claude reports; maintenance load during semesters; contributor attraction is earned by evals/demo, not guaranteed by architecture. None of these block MVP; all belong in the README's honest-limits section — that honesty is itself differentiator in this category.
