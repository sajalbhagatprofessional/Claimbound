"""Search service adapters: SearXNG, Tavily, and Exa."""

from claimbound.search.base import (
    USER_AGENT,
    SearchAuthError,
    SearchBlocked,
    SearchError,
    SearchHttpClient,
    SearchQuotaExhausted,
    SearchRequestRejected,
    SearchTemporaryFailure,
)
from claimbound.search.exa import ExaSearch
from claimbound.search.searxng import SearxngSearch
from claimbound.search.tavily import TavilySearch

__all__ = [
    "USER_AGENT",
    "ExaSearch",
    "SearchAuthError",
    "SearchBlocked",
    "SearchError",
    "SearchHttpClient",
    "SearchQuotaExhausted",
    "SearchRequestRejected",
    "SearchTemporaryFailure",
    "SearxngSearch",
    "TavilySearch",
]
