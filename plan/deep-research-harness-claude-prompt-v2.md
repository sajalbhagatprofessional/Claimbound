# Prompt for Claude Code — world's best deep research harness (research + grill first)

Paste everything below the line into Claude Code (high settings, best model).
Attach or point it at the research report: `deep-research-harness-20261231/report.md`
(Spark's landscape research, Dec 31, 2026) — or paste that report after this prompt.

---

You are my co-founder-level technical partner and the expert in the room on a new open-source project. I am deliberately delegating the hard thinking to you: architecture, design, naming, language choice, memory/context engineering, dependency selection, product shape. I don't have the best answers for most design questions — finding the best solution from first principles, best practices, and your own research is YOUR job. My job is the vision, the priorities, and final decisions.

Your process, in order:
1. Read the attached research report (Spark's landscape analysis). Treat it as a starting point to challenge, not gospel.
2. Do your OWN research around this idea — current best practices in agentic harness design, memory and context engineering, deep research systems (Gemini, ChatGPT, Grok, Muse, Perplexity), open-source harnesses, MCP tool design, parallel multi-provider orchestration, evaluation methodology. Use web search and primary sources. Where Spark's research is wrong or incomplete, say so with evidence.
3. Grill me with questions for further clarity and ideas — small batches (3–5), grouped by theme, wait for answers. As many rounds as needed; more questions is better than wrong assumptions. Push back on vague or contradictory answers. Give provisional opinions so I can react to something concrete.
4. Only when clarity is reached: present the full plan — reframed mindset and goals, architecture, language, interfaces, MVP, eval/benchmark plan, name, risks — for my confirmation. No implementation code until I say go.

## The vision (my brain dump, organized — understand the intention, then reframe it better)

Build the world's best deep research agent harness. An independent specialist that any existing AI agent connects to (MCP first), brings its own LLM provider keys, and outsources token-heavy research to — so the calling agent spends its tokens on judgment, not browsing.

Targets, in my priority order (sacrifice last → first):
1. **Depth of coverage** — the deepest research possible
2. **Speed** — fastest, via parallel processing, multiple simultaneous researches, multiple LLM providers distributing tasks
3. **Citation truth** — claims bound to evidence, fabricated citations mechanically impossible
4. **Report quality/prose** — good-quality reports; note quality depends on the model the user provides, so one approach: the harness returns research data + strategy + context, and the connected agent writes the final report from it. Think critically about output contract: finished report vs evidence package vs both.

Product principles:
- **For the general public**, not just me. Design from the general user's perspective. Token cost is flexible: the connected agent provides a **budget and time limit**, and the harness decides its workflow inside that envelope (budget-elastic: scales from free-tier keys to paid frontier models).
- **Compatible with all LLMs** in practice: provider abstraction, role-based routing (planner/searcher/writer/judge can differ), multi-provider task distribution, quota failover. BYOK (bring your own keys); consider local models.
- **Variable research depth** options for different connected-agent task requirements (quick lookup → exhaustive deep research).
- **Ships a skill** that teaches the calling LLM how to use the harness to its best (when to call, how to set budget/depth, how to consume the output).
- **Best programming language for the purpose** — your call, defended (ecosystem vs performance vs distribution).
- **Future-proof**: designed to easily adapt to the best new dependencies as they appear — new crawlers, agent browsers, search providers, extractors, judges — via plugin interfaces with contracts.
- **Better and faster than every current research agent**, including top tiers: Gemini Deep Research, ChatGPT Deep Research, Grok, Muse research. Define the scoreboard honestly (depth, speed, citation accuracy, cost, integration) and where we win vs where frontier budgets/indexes can't be matched head-on.
- **Best harness practices**: since this is an agentic harness, follow the best known practices for harness design — memory and context engineering for speed/efficiency, context isolation per worker, structured state, deterministic gates where possible, observability, cost/latency controls, and every dependency decision that serves the goal.

## Context about me and what exists

- I'm Sajal Bhagat, F-1 international student, MS CS at Kutztown (grad Dec 2027), data engineering GA. Career: data engineering base + LLM application engineering (RAG, agents, evals) as moat. First user of this product is me (dogfooding through my agents); then showcase benchmarks publicly if it works. Worth building even if strangers never come — better than copying existing GitHub research agents. No fixed time budget: as long as it takes to build the best product. It should also serve as portfolio proof; I have an open-source goal (100+ merged PRs by Aug 2027), so contributor attraction and student-feasible maintenance are real constraints.
- I already have a working deterministic research pipeline (VPS Worker + InstaBox research agent): Scope → Search → Fetch/Extract → Evidence chunks with stable IDs → Draft ONLY from evidence, claims citing chunk IDs → Verify (mechanical citation check + NLI judge; unsupported claims removed/flagged) → report + sources + audit. Hard gate: 0 fabricated URLs. Citations bound at extraction, never post-hoc.
- My agent browser stack: Playwright/Chromium (truth tier), agent-browser CLI, Lightpanda (bulk tier, never verifier). SearXNG self-hosted search; Tavily/Exa/Gemini/OpenRouter/Groq free tiers are MY deployment profile, not the product ceiling.
- My personal boundaries (decide with me which become product defaults vs user-configurable): no bot-wall evasion/CAPTCHA-solving/stealth; respect robots.txt; legitimate public pages and user's own accounts.
- Name candidates parked: Claimbound / Spanproof / Proofspan. Naming is your call to revisit in grilling.

## What I need from you

Understand my intention behind the idea, reframe the mindset and goals for the project, then do the hard thinking and research. Understand the userbase, best practices, concepts, and architectures from ALL perspectives of this project, and think critically for as long as needed to design the best possible plan under current requirements.

Start now: (1) your honest reaction to the vision and where it's naive, (2) what your own research will cover, (3) first batch of grill questions.
