# /// script
# requires-python = ">=3.12,<3.14"
# dependencies = ["gpt-researcher==0.17.0"]
# ///
"""Run GPT Researcher on one question: run_gpt_researcher.py request.json result.json

Needs OPENAI_API_KEY, plus OPENAI_BASE_URL for providers other than OpenAI, and RETRIEVER
with whatever that search service needs. GPTR_REPORT_TYPE can be research_report or deep.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for role in ("FAST_LLM", "SMART_LLM", "STRATEGIC_LLM"):
    os.environ[role] = f"openai:{request['model']}"
# Keyword filtering avoids a separate embedding model, which chat-only providers don't offer.
os.environ.setdefault("CONTEXT_FILTER", "keyword")

from gpt_researcher import GPTResearcher  # noqa: E402


async def main() -> dict:
    researcher = GPTResearcher(
        query=request["question"],
        report_type=os.environ.get("GPTR_REPORT_TYPE", "deep"),
        verbose=False,
    )
    await researcher.conduct_research()
    if not researcher.get_source_urls():
        # It would write a polite "no sources" report, hiding a broken search or network setup.
        sys.exit("GPT Researcher found no sources; check the search service and network")
    report = await researcher.write_report()
    return {
        "report": report,
        "sources": researcher.get_source_urls(),
        "cost_usd_reported": researcher.get_costs(),
    }


Path(sys.argv[2]).write_text(json.dumps(asyncio.run(main())), encoding="utf-8")
